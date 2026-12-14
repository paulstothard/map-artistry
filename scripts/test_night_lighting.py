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
    street_string,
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

    def test_interchange_colours_apply_to_connected_ramps_only(self):
        self.roads.loc[6, "kind"] = "primary"
        self.roads.loc[6, "geometry"] = LineString([(200, -100), (200, 100)])
        rule = RoadLighting(self.rule.names, 3, 5, "orange", ramp_colours=("white", "yellow"))
        _, colour, _ = road_lighting(self.roads, [rule])
        self.assertIn(colour[2], rule.ramp_colours)
        self.assertEqual(colour[2], colour[3])
        self.assertEqual(list(colour[4:]), ["", "", ""])
        _, reverse, _ = road_lighting(self.roads.iloc[::-1], [rule])
        np.testing.assert_array_equal(colour, reverse[::-1])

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

    def test_christmas_sequence_spans_names_and_mapped_poles(self):
        palette = ("red", "green", "blue")
        rule = RoadLighting(self.rule.names, 3, 5, "orange", palette)
        self.args.lighting = Lighting(roads=(rule,))
        self.args.variation = 0
        lamps = gpd.GeoDataFrame(
            {"highway": "street_lamp", "lamp_type": ["led"] * 4},
            geometry=[Point(270, 4), Point(32, 18), Point(250, 15), Point(80, 60)],
            crs=32612,
        )
        plain = street_lights(lamps, self.roads, self.args)
        self.assertTrue(all(g.christmas is None for g in plain))
        self.args.christmas = True
        festive = street_lights(lamps, self.roads, self.args)
        # A median lamp joins the string. A ramp and a similarly named
        # residential street retain their normal lighting.
        np.testing.assert_array_equal(festive[0].christmas[0], [0, 1])
        for original, decorated in zip(plain, festive):
            np.testing.assert_array_equal(original.xy, decorated.xy)
        samples = []
        for group in festive:
            if group.christmas is not None:
                ix, _ = group.christmas
                rgb = fixtures(group, self.args).rgb[ix] / group.power[ix, None]
                samples.extend(zip(group.xy[ix, 0], rgb))
        self.assertGreater(len(samples), 3)
        for n, (_, rgb) in enumerate(sorted(samples)):
            np.testing.assert_allclose(rgb, LIGHT_COLOURS[palette[n % 3]])

    def test_grouped_carriageways_share_a_colour(self):
        rule = RoadLighting(("ring",), christmas_colours=("red", "green"), christmas_spacing=100)
        lines = np.array([box(0, 0, 400, 400).exterior, box(10, 10, 390, 390).exterior.reverse()])
        points = np.array([Point(x, y) for x in (50, 150) for y in (0, 10)])
        rgb, _ = street_string(lines, points, rule)
        np.testing.assert_allclose(rgb[::2], rgb[1::2])
        self.assertNotEqual(rgb[0].argmax(), rgb[2].argmax())

    def test_christmas_skips_unlit_ways_named_links_and_other_rules(self):
        roads = self.roads.copy()
        roads.loc[1, "lighting"] = "no"
        roads.loc[2, "street"] = "Ring Road"
        lamps = gpd.GeoDataFrame(
            {"highway": ["street_lamp"] * 4},
            geometry=[Point(20, 4), Point(260, 0), Point(250, 15), Point(80, 60)],
            crs=32612,
        )
        self.args.christmas = True
        self.args.lighting = Lighting(
            roads=(
                RoadLighting(self.rule.names, christmas_colours=("blue",)),
                RoadLighting(("ring road west",), colour="orange"),
            )
        )
        groups = street_lights(lamps, roads, self.args)
        np.testing.assert_array_equal(groups[0].christmas[0], [0])
        self.assertEqual(groups[0].colour[3], "orange")

    def test_read_preset(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "preset.yaml"
            path.write_text(
                "roads: [{names: [Ring Road, Ring Road NW], power: 3, ramp_power: 5, colour: orange}]"
            )
            self.assertEqual(read_lighting(path, LIGHT_COLOURS), Lighting(roads=(self.rule,)))
            path.write_text(
                "roads: [{names: [Ring], christmas_colours: [red, green], "
                "christmas_spacing: 500, christmas_glow: 2.5}]"
            )
            rule = read_lighting(path, LIGHT_COLOURS).roads[0]
            self.assertEqual(rule.christmas_colours, ("red", "green"))
            self.assertEqual(rule.christmas_spacing, 500)
            self.assertEqual(rule.christmas_glow, 2.5)
            for bad in (
                "roads: [{names: Ring}]",
                "roads: [{names: [Ring], christmas_colours: []}]",
                "roads: [{names: [Ring], christmas_colours: [missing]}]",
                "roads: [{names: [Ring], christmas_spacing: 50}]",
                "roads: [{names: [Ring], christmas_glow: 2}]",
                "roads: [{names: [Ring], christmas_colours: [red], christmas_glow: -1}]",
                "roads: [{names: [Ring], christmas_colours: [red], christmas_glow: 11}]",
                "roads: [{names: [Ring], christmas_colours: [red], christmas_spacing: -1}]",
                "saturation: .nan",
                "roads: [{names: [Ring], power: -2}]",
                "typo: true",
            ):
                path.write_text(bad)
                with self.assertRaises(ValueError):
                    read_lighting(path, LIGHT_COLOURS)


if __name__ == "__main__":
    unittest.main()
