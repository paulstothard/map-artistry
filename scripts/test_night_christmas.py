"""Offline tests for Christmas strings on synthetic building footprints."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import geopandas as gpd
import numpy as np
import shapely
from shapely.geometry import LineString, Point, box

from night_lighting import ChristmasLighting, LandmarkLighting, Lighting, read_lighting
from night_simulation import LIGHT_COLOURS, building_lights, christmas_lights, parse_args


class ChristmasTests(unittest.TestCase):
    def test_opt_in_and_building_exclusions(self):
        args = parse_args(["Town"])
        self.assertFalse(args.christmas)
        shapes = [box(x - 6, -6, x + 6, 6) for x in range(0, 100, 20)]
        buildings = gpd.GeoDataFrame(
            {
                "building": ["hotel", "house", "house", "shed", "warehouse"],
                "lit": ["yes", "yes", "no", "yes", "yes"],
            },
            geometry=shapes,
            crs=3857,
        )
        roads = gpd.GeoDataFrame(
            {"kind": ["residential"]}, geometry=[LineString([(-10, -10), (100, -10)])], crs=3857
        )
        land = gpd.GeoDataFrame(geometry=[], crs=3857)
        doors = gpd.GeoDataFrame(
            {"entrance": ["yes", "yes"]}, geometry=[Point(17, -6), Point(22, -6)], crs=3857
        )
        args.lighting = Lighting(
            landmarks=(LandmarkLighting("Hotel", (0, 0), ("pink",)),),
            christmas=ChristmasLighting(coverage=1, colours=("green",)),
        )
        plain = building_lights(buildings, roads, land, doors, args, 50)
        self.assertIsNone(plain.christmas)
        args.christmas = True
        festive = building_lights(buildings, roads, land, doors, args, 50)
        np.testing.assert_array_equal(plain.xy, festive.xy)
        np.testing.assert_array_equal(plain.intensity, festive.intensity)
        np.testing.assert_allclose(festive.christmas.xy, [[17, -6]])
        self.assertEqual(festive.christmas.rgb.argmax(), 1)

    def test_repeatable_colours_and_energy_across_scales(self):
        args = parse_args(["Town", "--christmas"])
        args.lighting = Lighting(christmas=ChristmasLighting(coverage=1))
        keys = np.arange(100, dtype=np.uint64)
        rings = shapely.get_exterior_ring(shapely.box(keys * 30, 0, keys * 30 + 15, 20))

        def draw(metres):
            return christmas_lights(rings, np.zeros(len(keys)), keys, args, metres)

        close, wide = draw(0.2), draw(100)
        self.assertGreater(len(close.xy), len(wide.xy))
        self.assertEqual(len(wide.xy), len(keys))
        np.testing.assert_array_equal(close.rgb, draw(0.2).rgb)
        np.testing.assert_allclose(close.rgb.sum(axis=0), wide.rgb.sum(axis=0))
        owners = (close.xy[:, 0] // 30).astype(int)
        self.assertTrue(np.all(shapely.distance(rings[owners], shapely.points(close.xy)) < 1e-8))
        args.lighting = Lighting(christmas=ChristmasLighting(coverage=0))
        self.assertIsNone(draw(1))

    def test_preset(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "lights.yaml"
            path.write_text("christmas: {coverage: 0.5, power: 2, colours: [red, green]}")
            self.assertEqual(
                read_lighting(path, LIGHT_COLOURS).christmas,
                ChristmasLighting(0.5, 2, ("red", "green")),
            )
            for setting in (
                "coverage: 1.1",
                "power: -1",
                "colours: []",
                "colours: [unknown]",
                "typo: 0",
            ):
                path.write_text("christmas: {" + setting + "}")
                with self.assertRaises(ValueError):
                    read_lighting(path, LIGHT_COLOURS)
