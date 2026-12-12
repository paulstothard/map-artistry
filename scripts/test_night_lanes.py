"""Offline tests for lane inference, vehicle headings and divided roads."""

import unittest

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString

from night_lanes import pavement_shapes, separate_carriageways
from night_roads import lane_marks
from night_simulation import parse_args, prepare_roads, vehicles


def eastbound_way(fallback="right", **tags):
    data = {"highway": "secondary", **tags}
    ways = gpd.GeoDataFrame([data], geometry=[LineString([(0, 0), (200, 0)])], crs=32612)
    return prepare_roads(ways, fallback)


def cars(roads):
    # Saturate every slot to inspect all lanes, regardless of the seed.
    args = parse_args(["Test", "--variation", "0", "--traffic", "100"])
    roads["developed"] = True
    front, beams, rear = vehicles(roads, roads, args)
    return (front.xy + rear.xy) / 2, beams.axis


class LaneTests(unittest.TestCase):
    def test_traffic_side_and_way_override(self):
        for fallback, tags, sign in [
            ("right", {}, 1),
            ("left", {}, -1),
            ("left", {"driving_side": "right"}, 1),
        ]:
            xy, direction = cars(eastbound_way(fallback, **tags))
            self.assertEqual(set(direction[:, 0]), {-1, 1})
            np.testing.assert_allclose(xy[:, 1], -1.6 * sign * direction[:, 0])

    def test_one_way_headings(self):
        for tags, heading in [
            ({"oneway": "yes"}, 1),
            ({"oneway": "-1"}, -1),
            ({"junction": "roundabout"}, 1),
            ({"highway": "motorway"}, 1),
        ]:
            xy, direction = cars(eastbound_way(lanes="2", **tags))
            self.assertEqual(set(xy[:, 1]), {-1.6, 1.6})
            np.testing.assert_array_equal(direction[:, 0], heading)

    def test_asymmetric_counts_and_markings(self):
        road = eastbound_way(**{"lanes:forward": "2", "lanes:backward": "1"})
        xy, direction = cars(road)
        self.assertEqual(set(xy[direction[:, 0] > 0, 1]), {-3.2, 0})
        self.assertEqual(set(xy[direction[:, 0] < 0, 1]), {3.2})
        stripes = list(lane_marks(road))
        self.assertEqual(stripes[0].bounds, (0, 1.6, 200, 1.6))
        self.assertGreater(len(stripes), 2)
        for dash in stripes[1:]:
            self.assertAlmostEqual(dash.length, 3)
            self.assertEqual(dash.bounds[1], -1.6)

    def test_centre_turn_lane_is_clear(self):
        for tags in [{"lanes:both_ways": "1"}, {}]:
            road = eastbound_way(lanes="3", **tags)
            road.geometry = separate_carriageways(road)
            xy, direction = cars(road)
            np.testing.assert_allclose(xy[:, 1], -3.2 * direction[:, 0])
            self.assertEqual(len(list(lane_marks(road))), 2)

    def test_estimates_and_conflicts(self):
        for tags, expected in [
            ({"turn:lanes:forward": "through|right"}, (3, 2, 1)),
            ({"lanes": "bad", "width": "13 m"}, (4, 2, 2)),
            ({"lanes": "2", "width": "13 m", "lanes:forward": "8"}, (2, 1, 1)),
            ({"highway": "motorway"}, (2, 2, 0)),
            ({"highway": "motorway", "oneway": "no"}, (2, 1, 1)),
            ({"highway": "service"}, (1, 1, 0)),
        ]:
            road = eastbound_way(**tags).iloc[0]
            self.assertEqual((road.lane_count, road.forward_lanes, road.backward_lanes), expected)

    def test_divided_road_merge(self):
        ways = gpd.GeoDataFrame(
            {
                "highway": "secondary",
                "name": "Example",
                "oneway": ["yes", "yes", "no"],
                "lanes": ["2", "1", "2"],
            },
            geometry=[
                LineString(coords)
                for coords in [[(-55, -3.2), (0, 0)], [(0, 0), (-55, 1.6)], [(0, 0), (100, 0)]]
            ],
            crs=32612,
        )
        roads = prepare_roads(ways)
        roads.geometry = separate_carriageways(roads)
        np.testing.assert_allclose(roads.taper_end, [3.2, 0, 0])
        xy, direction = cars(roads)
        self.assertTrue(np.all(xy[:, 1] * direction[:, 0] < 0))
        self.assertLess(np.max(np.abs(xy[np.abs(xy[:, 0]) < 17, 1])), 2.2)
        shapes = pavement_shapes(roads, roads.lane_count.to_numpy() * 1.6)
        self.assertTrue(all(p.is_valid for p in shapes))
        self.assertLess(shapes[0].intersection(shapes[1]).area, 1)


if __name__ == "__main__":
    unittest.main()
