"""Offline checks for the optional standard-map underlay."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import geopandas as gpd
import numpy as np
from PIL import Image
import rasterio
from rasterio.transform import from_bounds
from shapely.geometry import LineString, box
import yaml

from night_background import render_background
from night_data import LAYERS, load_view
from night_simulation import add_background, parse_args, prepare_scene, render_view
from night_lighting import Lighting


class NightBackgroundTests(unittest.TestCase):
    def test_opt_in_and_screen(self):
        self.assertFalse(parse_args(["Place"]).background)
        lights = Image.new("RGB", (1, 1), (0, 128, 255))
        base = Image.new("RGB", (1, 1), (100, 100, 100))
        self.assertEqual(add_background(lights, base, 0).tobytes(), lights.tobytes())
        self.assertEqual(add_background(lights, base, 0.5).getpixel((0, 0)), (50, 153, 255))

    def test_water_is_flat_after_haze_and_bridge_lights_survive(self):
        args = parse_args(
            ["Place", "--background", "--width", "2", "--height", "2", "--dpi", "100"]
        )
        args.lighting = Lighting(realism=True)
        layers = {key: gpd.GeoDataFrame(geometry=[], crs=3857) for key in LAYERS}
        layers["highway"] = gpd.GeoDataFrame(
            {"highway": ["primary", "primary"], "lit": "yes"},
            geometry=[LineString([(0, 500), (1000, 500)]), LineString([(490, 0), (490, 1000)])],
            crs=3857,
        )
        layers["ocean"] = gpd.GeoDataFrame(geometry=[box(500, 0, 1000, 1000)], crs=3857)
        scene = prepare_scene(layers, (0, 0, 1000, 1000), args)
        bg = Image.new("RGB", (200, 200), (17, 35, 57))
        args.haze = 2
        hazy = np.asarray(render_view(scene, bg, args))
        np.testing.assert_array_equal(hazy, np.asarray(render_view(scene, bg, args)))
        args.haze = 0
        clear = np.asarray(render_view(scene, bg, args))
        water = scene.water[scene.pad : -scene.pad, scene.pad : -scene.pad]
        self.assertTrue(water[:80, 100:].all())
        np.testing.assert_array_equal(hazy[water], clear[water])
        self.assertTrue((hazy[water] == hazy[0, -1]).all())
        self.assertGreater(hazy[98:102, 110:].max(), 60)
        self.assertTrue(np.any(hazy[:, :98] != clear[:, :98]))

    def test_narrow_bridge_crosses_water_between_pixel_centres(self):
        args = parse_args(
            ["Place", "--background", "--width", "1", "--height", "1", "--dpi", "100"]
        )
        args.lighting = Lighting(realism=True)
        layers = {key: gpd.GeoDataFrame(geometry=[], crs=3857) for key in LAYERS}
        layers["water"] = gpd.GeoDataFrame(geometry=[box(300, 0, 1700, 2000)], crs=3857)
        # At 20 metres per pixel the entire deck fits between two rows.
        layers["highway"] = gpd.GeoDataFrame(
            {"highway": ["secondary"], "bridge": ["yes"], "lit": ["yes"]},
            geometry=[LineString([(0, 1000), (2000, 1000)])],
            crs=3857,
        )
        scene = prepare_scene(layers, (0, 0, 2000, 2000), args)
        water = scene.water[scene.pad : -scene.pad, scene.pad : -scene.pad]
        self.assertTrue((~water[49:51, 20:80]).any(axis=0).all())
        self.assertTrue(water[48, 20:80].all())
        self.assertTrue(water[51, 20:80].all())

    def test_missing_cache_never_downloads(self):
        with TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "cached roads"):
                load_view(Path(folder), "place", "Place", "0,0", 2, 1, local_only=True)

    def test_map_overlay_and_off_centre_view(self):
        with TemporaryDirectory() as folder:
            workspace = Path(folder)
            params = [
                "Place",
                "--workspace",
                folder,
                "--background",
                "--width",
                "3",
                "--height",
                "2",
                "--dpi",
                "80",
                "--span-km",
                "3",
            ]
            data = workspace / "downloads/regions/place"
            (data / "layers").mkdir(parents=True)
            area = (-0.09, -0.06, 0.09, 0.06)
            gpd.GeoDataFrame(geometry=[box(*area)], crs=4326).to_file(data / "area.geojson")
            for layer, bounds in [
                ("water", (0.04, 0, 0.09, 0.06)),
                ("ocean", (-0.09, -0.06, -0.01, 0.06)),
            ]:
                gpd.GeoDataFrame(geometry=[box(*bounds)], crs=4326).to_file(
                    data / f"layers/{layer}.gpkg"
                )
            for name, count in [("satellite", 3), ("dem", 1)]:
                with rasterio.open(
                    data / f"{name}.tif",
                    "w",
                    driver="GTiff",
                    count=count,
                    width=48,
                    height=32,
                    dtype="uint8",
                    crs="EPSG:4326",
                    transform=from_bounds(*area, 48, 32),
                ) as raster:
                    raster.write(np.full((count, 32, 48), 60, np.uint8))
            prefix = workspace / "configs/place-night-simulation"
            prefix.parent.mkdir()
            Path(f"{prefix}-overlay.yaml").write_text(
                "map: {night_background_opacity: 0.25}\nlayers:\n  water:\n    default: {alpha: 1, fc: '#ff0000'}\n"
            )
            args = parse_args(params, build=True)
            # A 3:2 view straddling the western shore, entirely north of the equator.
            image, opacity = render_background(args, 4326, (0.025, 0.01, 0.055, 0.03))
            self.assertEqual(opacity, 0.25)
            self.assertEqual(image.size, (240, 160))
            self.assertEqual(image.getpixel((180, 80)), (255, 0, 0))
            self.assertLess(image.getpixel((60, 80))[0], 120)
            final = yaml.safe_load(Path(f"{prefix}-final.yaml").read_text())
            self.assertEqual(final["layers"]["water"]["default"]["alpha"], 1)
            self.assertEqual(final["layers"]["ocean"]["default"]["alpha"], 1)
            self.assertNotIn("hillshade_texture", final["layers"]["ocean"]["default"])
            self.assertFalse(final["map"]["terrain"]["visible"])
            self.assertEqual(final["map"]["hillshade"]["alpha"], 0)

    def test_raster_only_and_ocean_without_dem(self):
        with TemporaryDirectory() as folder:
            workspace = Path(folder)
            params = [
                "Place",
                "--workspace",
                folder,
                "--background",
                "--span-km",
                "region",
                "--width",
                "2",
                "--height",
                "2",
                "--dpi",
                "80",
            ]
            data = workspace / "downloads/regions/place"
            data.mkdir(parents=True)
            bounds = (-0.01, -0.01, 0.01, 0.01)
            gpd.GeoDataFrame(geometry=[box(*bounds)], crs=4326).to_file(data / "area.geojson")
            with rasterio.open(
                data / "satellite.tif",
                "w",
                driver="GTiff",
                count=3,
                width=32,
                height=32,
                dtype="uint8",
                crs="EPSG:4326",
                transform=from_bounds(*bounds, 32, 32),
            ) as dst:
                dst.write(np.full((3, 32, 32), 155, np.uint8))
            args = parse_args(params, build=True)
            image, _ = render_background(args, 4326, bounds)
            self.assertGreater(image.getpixel((80, 80))[0], 50)
            (data / "layers").mkdir()
            gpd.GeoDataFrame(geometry=[box(*bounds)], crs=4326).to_file(data / "layers/ocean.gpkg")
            prefix = workspace / "configs/place-night-background"
            Path(f"{prefix}-overlay.yaml").write_text(
                "map: {night_background_opacity: 0.3}\nlayers:\n  ocean:\n    default: {alpha: 1, fc: '#123456'}\n"
            )
            args = parse_args([*params, "--background-opacity", "0.5"], build=True)
            image, opacity = render_background(args, 4326, bounds)
            self.assertEqual(opacity, 0.5)
            self.assertEqual(image.getpixel((80, 80)), (18, 52, 86))
            cfg = yaml.safe_load(args.config_path.read_text())
            self.assertEqual(cfg["map"]["night_background_opacity"], 0.5)
            self.assertFalse(cfg["layers"]["ocean"]["default"]["palette"])
