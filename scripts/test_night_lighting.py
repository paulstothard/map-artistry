"""Offline tests for opt-in night lighting presets."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, Point, box

from night_lighting import LandmarkLighting, Lighting, RoadLighting, read_lighting, road_lighting
from night_simulation import (
    LIGHT_COLOURS,
    fixtures,
    landmark_lights,
    parse_args,
    prepare_roads,
    street_lights,
)


class LandmarkTests(unittest.TestCase):
    def setUp(self):
        self.args = parse_args(["Test"])
        self.buildings = gpd.GeoDataFrame(
            {"id": [1, 1]}, geometry=[box(-20, -20, 20, 20), box(25, -20, 65, 20)], crs=3857
        )

    def test_anchor_selects_one_part_and_one_side(self):
        rule = LandmarkLighting("Test", (0, 0), ("green",), facing=180, spread=0)
        self.args.lighting = Lighting(landmarks=(rule,))
        (lights,) = landmark_lights(self.buildings, self.args)
        self.assertGreater(len(lights.xy), 0)
        self.assertTrue((lights.xy[:, 1] == -20).all())
        self.assertTrue((lights.rgb.argmax(axis=1) == 1).all())
        self.buildings["lit"] = "no"
        self.assertFalse(list(landmark_lights(self.buildings, self.args)))

    def test_no_match_or_ambiguous(self):
        rule = LandmarkLighting("Test", (0, 0), ("blue",))
        self.args.lighting = Lighting(landmarks=(rule,))
        self.assertFalse(list(landmark_lights(self.buildings.iloc[1:], self.args)))
        self.buildings.loc[1, "geometry"] = box(-2, -2, 2, 2)
        self.assertFalse(list(landmark_lights(self.buildings, self.args)))

    def test_palette_and_wash(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "preset.yaml"
            path.write_text("landmarks: [{at: [0, 0], colours: [blue, pink], spread: 6}]")
            self.args.lighting = read_lighting(path, LIGHT_COLOURS)
            for bad in (
                "at: [91,0], colours: [blue]",
                "at: [0,0], colours: []",
                "at: [0,0], colours: [invalid]",
            ):
                path.write_text("landmarks: [{" + bad + "}]")
                with self.assertRaises(ValueError):
                    read_lighting(path, LIGHT_COLOURS)
        (lights,) = landmark_lights(self.buildings, self.args)
        self.assertTrue((np.abs(lights.xy) < 20).all())
        self.args.dpi *= 2
        (repeat,) = landmark_lights(self.buildings.iloc[:1], self.args)
        np.testing.assert_array_equal(repeat.xy, lights.xy)
        np.testing.assert_array_equal(repeat.rgb, lights.rgb)


class RoadLightingTests(unittest.TestCase):
    def setUp(self):
        self.args = parse_args(["Test"])
        self.rule = RoadLighting(("ring road", "ring road nw"), 3, 5, "orange")
        self.roads = prepare_roads(
            gpd.GeoDataFrame(
                {
                    "highway": [
                        "motorway",
                        "motorway",
                        "motorway_link",
                        "motorway_link",
                        "motorway_link",
                        "motorway_link",
                        "residential",
                    ],
                    "name": ["Ring Road", "RING ROAD NW", "", "", "", "", "Ring Road West"],
                    "lit": ["yes", "yes", "", "", "yes", "no", "yes"],
                },
                geometry=[
                    LineString([(0, 0), (180, 0)]),
                    LineString([(180, 0), (300, 0)]),
                    LineString([(180, 0), (250, 15)]),
                    LineString([(250, 15), (300, 60)]),
                    LineString([(100, -20), (100, 20)]),
                    LineString([(0, 0), (0, 150)]),
                    LineString([(0, 60), (300, 60)]),
                ],
                crs=32612,
            )
        )
        self.roads["developed"] = True

    def test_connected_ramps_only(self):
        power, colour, ramp = road_lighting(self.roads, [self.rule])
        np.testing.assert_array_equal(power, [3, 3, 5, 5, 1, 1, 1])
        np.testing.assert_array_equal(ramp, [False, False, True, True, False, False, False])
        self.assertEqual(list(colour), ["orange"] * 4 + [""] * 3)
        power, _, _ = road_lighting(self.roads, [RoadLighting(("ring road",), 4)])
        np.testing.assert_array_equal(power, [4, 1, 1, 1, 1, 1, 1])

    def test_mapped_technology_and_unrelated_street(self):
        lamps = gpd.GeoDataFrame(
            {"highway": "street_lamp", "lamp_type": ["led", "", ""]},
            geometry=[Point(20, 4), Point(70, 4), Point(70, 56)],
            crs=32612,
        )
        default = fixtures(street_lights(lamps, self.roads, self.args)[0], self.args)
        self.args.lighting = Lighting(roads=(self.rule,))
        adjusted = fixtures(street_lights(lamps, self.roads, self.args)[0], self.args)
        np.testing.assert_allclose(adjusted.rgb[0], default.rgb[0] * 3)
        self.assertGreater(adjusted.rgb[1, 0], adjusted.rgb[1, 2] * 10)
        np.testing.assert_array_equal(adjusted.rgb[2], default.rgb[2])

    def test_read_preset(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "preset.yaml"
            path.write_text(
                "roads: [{names: [Ring Road, Ring Road NW], power: 3, ramp_power: 5, colour: orange}]"
            )
            self.assertEqual(read_lighting(path, LIGHT_COLOURS), Lighting(roads=(self.rule,)))
            for bad in (
                "roads: [{names: Ring}]",
                "saturation: .nan",
                "roads: [{names: [Ring], power: -2}]",
                "typo: true",
            ):
                path.write_text(bad)
                with self.assertRaises(ValueError):
                    read_lighting(path, LIGHT_COLOURS)


if __name__ == "__main__":
    unittest.main()
