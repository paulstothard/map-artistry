"""Offline regression checks for the shared camera, weather and lamp geometry."""

from dataclasses import replace
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

import geopandas as gpd
import numpy as np
from PIL import Image
import rasterio
from rasterio.transform import from_bounds
from shapely.geometry import box, LineString, Point
import shapely
import yaml

from night_aerial import atmosphere
from night_data import LAYERS
from night_lighting import Camera, Clouds, Lighting, RoadLighting, Snow, parse_lighting
from night_perspective import terrain_grid
from night_poles import regular_distances
from night_simulation import (
    LIGHT_COLOURS,
    christmas_bloom,
    fixtures,
    parse_args,
    prepare_scene,
    render_view,
    street_sources,
    street_string,
)


class WeatherTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.argv = [
            "Fixture",
            "--workspace",
            work.name,
            "--width",
            "2",
            "--height",
            "1",
            "--dpi",
            "100",
        ]
        self.args = parse_args(self.argv)
        self.bounds = (0, 0, 1000, 500)
        self.layers = {k: gpd.GeoDataFrame(geometry=[], crs=3857) for k in LAYERS}
        self.layers["highway"] = gpd.GeoDataFrame(
            {
                "highway": ["motorway", "motorway", "street_lamp", "street_lamp"],
                "lit": "yes",
                "name": ["Example", "Example", None, None],
            },
            geometry=[
                LineString([(0, 230), (1000, 230)]),
                LineString([(1000, 270), (0, 270)]),
                Point(500, 250),
                Point(700, 220),
            ],
            crs=3857,
        )
        self.layers["building"] = gpd.GeoDataFrame(
            {"building": ["office"], "height": ["43"]}, geometry=[box(460, 300, 485, 340)], crs=3857
        )
        self.layers["water"] = gpd.GeoDataFrame(geometry=[box(0, 0, 250, 130)], crs=3857)
        self.layers["ocean"] = gpd.GeoDataFrame(geometry=[box(750, 0, 1000, 130)], crs=3857)

    def scene(self):
        return prepare_scene(self.layers, self.bounds, self.args)

    def test_merged_options_and_validation(self):
        self.assertEqual(self.args.lighting, Lighting())
        folder = self.root / "configs"
        folder.mkdir()
        (folder / "fixture-night-simulation-overlay.yaml").write_text(
            "map:\n  night_simulation:\n    snow: {coverage: 0.6}\n    camera: {tilt: 41}\n"
        )
        preset = self.root / "one.yaml"
        preset.write_text(
            "map:\n  night_simulation:\n    snow: {road_clearing: 1}\n    clouds: {coverage: 0.23}"
        )
        a = parse_args([*self.argv, "--lighting", str(preset)], build=True)
        self.assertEqual(a.lighting.snow, Snow(0.6, 1, 0))
        self.assertEqual(a.lighting.clouds, Clouds(0.23, 1))
        self.assertEqual(a.lighting.camera, Camera(41, 0))
        final = yaml.safe_load(a.config_path.read_text())["map"]["night_simulation"]
        self.assertEqual(final["snow"]["frozen_water"], 0)
        for value in (
            "snow: true",
            "snow: {coverage: 1.1}",
            "snow: {road_clearing: -1}",
            "snow: {frozen_water: true}",
            "camera: {tilt: 62}",
            "camera: {heading: .nan}",
            "clouds: {density: 4}",
            "clouds: {covrage: 0.3}",
        ):
            with self.assertRaises(ValueError):
                parse_lighting(yaml.safe_load(value), LIGHT_COLOURS)

    def test_snow_on_land_and_optional_inland_ice(self):
        self.args.lighting = Lighting(snow=Snow(0.9, 1, 0.6))
        scene = self.scene()
        p = scene.pad
        cover = scene.snow[p:-p, p:-p]
        self.assertGreater(cover[20, 100], cover[54, 100])
        self.assertEqual(cover[90, 190], 0)
        self.assertAlmostEqual(cover[90, 10] / 255, 0.54, places=2)
        self.args.lighting = Lighting(snow=Snow(0.9, 0, 0))
        full = self.scene().snow[p:-p, p:-p]
        self.assertGreater(full[54, 100], cover[54, 100])
        self.assertEqual(full[90, 10], 0)

    def test_median_only_and_power_conservation(self):
        self.args.lighting = Lighting(realism=True)
        group = self.scene().street[0]
        self.assertEqual(group.arms[0].tolist(), [0])
        ordinary = fixtures(group, self.args)
        paired, aim = street_sources(group, self.args)
        np.testing.assert_allclose(paired.rgb.sum(axis=0), ordinary.rgb.sum(axis=0))
        np.testing.assert_array_equal(paired.rgb[0], paired.rgb[-1])
        np.testing.assert_array_equal(paired.xy[1], ordinary.xy[1])
        np.testing.assert_allclose(sorted((paired.xy + aim)[[0, -1], 1]), [232.6, 267.4])

    def test_glow_changes_only_the_halo_of_decorated_lamps(self):
        rule = RoadLighting(("example",), christmas_colours=("red",))
        self.args.christmas = True
        self.args.lighting = Lighting(realism=True, roads=(rule,))
        original = self.scene()
        self.args.lighting = Lighting(realism=True, roads=(replace(rule, christmas_glow=2.5),))
        decorated = self.scene()
        for plain, glowing in zip(original.street, decorated.street):
            a, b = (street_sources(group, self.args)[0] for group in (plain, glowing))
            np.testing.assert_array_equal(a.xy, b.xy)
            np.testing.assert_array_equal(a.rgb, b.rgb)

        def halo(scene):
            # The first mapped lamp is a two-arm median pole.
            source, _ = street_sources(scene.street[0], self.args)
            return christmas_bloom(scene.street[:1], [source], self.bounds, (100, 200), 5, 200)

        self.assertIsNone(halo(original))
        bloom = halo(decorated)
        self.assertGreater(bloom[50, 100, 0], 0)
        self.assertEqual(bloom[10, 20, 0], 0)
        np.testing.assert_allclose(bloom[:, :, 1], bloom[:, :, 0] * 0.015, rtol=1e-5)
        self.args.christmas = False
        self.assertIsNone(halo(self.scene()))

    def test_spacing_and_parallel_colour_runs(self):
        line = LineString([(0, 0), (600, 0)])
        poles = shapely.STRtree([Point(d, 0) for d in [0, 60, 120, 180, 240, 420, 480, 540, 600]])
        np.testing.assert_allclose(regular_distances(line, poles, 42), [300, 360])
        palette = RoadLighting(
            ("ring",), christmas_colours=("green", "red"), christmas_spacing=200, christmas_glow=2.5
        )
        colour, glow = street_string(
            np.array([line, LineString([(560, 30), (0, 30)])]),
            shapely.points([[10, 0], [10, 30], [100, 0], [250, 0]]),
            palette,
        )
        self.assertGreater(glow[2], glow[0])
        self.assertAlmostEqual(glow[0], glow[1])
        np.testing.assert_array_equal(colour[:3], [LIGHT_COLOURS["green"]] * 3)
        np.testing.assert_array_equal(colour[3], LIGHT_COLOURS["red"])

    def test_missing_dem_fails_instead_of_flat_fallback(self):
        with self.assertRaisesRegex(ValueError, "DEM"):
            terrain_grid(self.args.dem_path, 3857, self.bounds, (64, 32))

    def test_no_implicit_flat_projection_outside_dem(self):
        path = self.args.dem_path
        path.parent.mkdir(parents=True)
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            crs=3857,
            width=50,
            height=50,
            count=1,
            transform=from_bounds(0, 0, 500, 500, 50, 50),
            dtype="float32",
        ) as dem:
            dem.write(np.ones((50, 50), dtype="f"), 1)
        with self.assertRaisesRegex(ValueError, "cover"):
            terrain_grid(path, 3857, self.bounds, (100, 50))

    @unittest.skipUnless(shutil.which("c++"), "optional C++17 renderer")
    def test_scattered_clouds_leave_gaps_and_transmit_city_lights(self):
        # Isolate the cloud layer from haze and compare the same bank at
        # two densities. Transmission is the fraction of street contrast left.
        image = Image.new("RGB", (192, 112), (70, 70, 70))
        self.args.seed = 42
        self.args.haze = 0
        self.args.lighting = Lighting(clouds=Clouds(0.5, 0.9))
        light, _ = atmosphere(image, self.args, 10000)
        self.assertGreater(np.mean(light > 0.5), 0.9)
        self.assertGreater(np.mean(light < 0.9), 0.05)
        self.args.lighting = Lighting(clouds=Clouds(0.5, 1.8))
        dense, _ = atmosphere(image, self.args, 10000)
        self.assertLess(dense.mean(), light.mean())
        np.testing.assert_allclose(dense, light**2, atol=1e-5)

    @unittest.skipUnless(shutil.which("c++"), "optional C++17 renderer")
    def test_wide_view_groups_clouds_into_banks(self):
        image = Image.new("RGB", (256, 256))
        self.args.lighting = Lighting(clouds=Clouds(0.2, 0.9))
        for seed in (42, 17, 51):
            with self.subTest(seed=seed):
                self.args.seed = seed
                transmission, _ = atmosphere(image, self.args, 48000)
                # Compare 6 km squares. Scattered weather should leave some
                # squares clear and concentrate most extinction in a few banks.
                cover = (1 - transmission).reshape(8, 32, 8, 32).mean(axis=(1, 3))
                self.assertGreater(np.mean(cover < 0.001), 0.2)
                densest_quarter = np.sort(cover.ravel())[-16:]
                self.assertGreater(densest_quarter.sum(), 0.65 * cover.sum())

    @unittest.skipUnless(shutil.which("c++"), "optional C++17 renderer")
    def test_clouds_and_snow_independent_in_both_views(self):
        path = self.args.dem_path
        path.parent.mkdir(parents=True)
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            crs=3857,
            width=100,
            height=50,
            count=1,
            transform=from_bounds(*self.bounds, 100, 50),
            dtype="float32",
        ) as dem:
            dem.write(np.tile(np.linspace(0, 30, 100, dtype="f"), (50, 1)), 1)
        self.assertGreater(np.ptp(terrain_grid(path, 3857, self.bounds, (50, 25))), 28)
        bg = Image.new("RGB", (200, 100), (10, 20, 40))
        bg.info["Imagery"] = "test credit"
        for tilt in (0, 43):
            outputs = []
            for snow in (0, 0.85):
                self.args.lighting = Lighting(snow=Snow(snow), camera=Camera(tilt, 25))
                scene = self.scene()

                def draw(coverage, density):
                    self.args.lighting = replace(
                        self.args.lighting, clouds=Clouds(coverage, density)
                    )
                    image = render_view(scene, bg, self.args)
                    self.assertEqual(image.size, bg.size)
                    self.assertEqual(image.info["Imagery"], "test credit")
                    return image.tobytes()

                clear = draw(0, 1)
                self.assertEqual(clear, draw(0.5, 0))
                cloudy = draw(0.5, 1)
                self.assertNotEqual(clear, cloudy)
                self.assertEqual(cloudy, draw(0.5, 1))
                outputs.append(clear)
            self.assertNotEqual(*outputs)
