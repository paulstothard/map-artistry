"""Run offline with python scripts/test_night_traffic.py."""

import unittest

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, Point

from night_lighting import Lighting
from scipy.spatial import cKDTree
from night_roads import draw_vehicles, road_detail
from night_simulation import (
    Sources,
    parse_args,
    prepare_roads,
    street_lights,
    traffic_flow,
    vehicles,
)


class RoadDetailTests(unittest.TestCase):
    def vehicle(self, metres, heading):
        axis = np.array([heading], dtype=float)
        traffic = [
            Sources(2 * axis, np.array([[0.5, 0.5, 0.5]])),
            Sources(7 * axis, np.array([[0.25, 0.25, 0.25]]), axis),
            Sources(-2 * axis, np.array([[0.33, 0.012, 0.003]])),
        ]
        image = np.zeros((101, 301, 3), dtype=np.float32)
        bounds = np.array([-150.5, -50.5, 150.5, 50.5]) * metres
        draw_vehicles(
            image,
            traffic,
            np.ones(image.shape[:2]),
            bounds,
            metres,
            np.array([0.5]),
            np.array([0.5]),
        )
        return image

    def test_headlights_taillights_and_forward_spill(self):
        image = self.vehicle(0.1, [1, 0])
        for y in (43, 57):
            self.assertGreater(image[y, 171, 2], 5 * image[50, 171, 2])
            self.assertGreater(image[y, 129, 0], 5 * image[50, 129, 0])
            self.assertGreater(image[y, 129, 0], 10 * image[y, 129, 1])
        self.assertGreater(image[50, 230, 1], image[50, 70, 1])
        np.testing.assert_allclose(image[:, ::-1], self.vehicle(0.1, [-1, 0]), atol=1e-6)

    def test_detail_fades_with_pixel_size(self):
        self.assertEqual(road_detail(0.2), 1)
        self.assertTrue(0 < road_detail(1) < 1)
        self.assertEqual(road_detail(1.6), 0)
        self.assertFalse(self.vehicle(2, [1, 0]).any())

    def test_sidewalk_shares_street_lamps(self):
        hw = gpd.GeoDataFrame(
            {"highway": ["secondary", "footway"], "lit": "yes"},
            geometry=[LineString([(0, y), (400, y)]) for y in (0, 5)],
            crs=32612,
        )
        roads = prepare_roads(hw)
        roads["developed"] = True
        groups = street_lights(hw, roads, parse_args(["Test"]), detail=1)
        self.assertGreater(len(groups[1].xy), 5)
        for xy in groups[2].xy:
            self.assertGreater(np.linalg.norm(groups[1].xy - xy, axis=1).min(), 16)


class NightTrafficTests(unittest.TestCase):
    def setUp(self):
        self.args = parse_args(["Test"])
        # A continuous route split into 100 m ways, as at city blocks.
        self.highways = gpd.GeoDataFrame(
            {"id": np.arange(200, 1200), "highway": "secondary", "oneway": "yes", "lanes": "2"},
            geometry=[LineString([(x, 0), (x + 100, 0)]) for x in range(0, 100000, 100)],
            crs=32612,
        )
        self.roads = prepare_roads(self.highways)
        self.roads["developed"] = True

    def headlights(self):
        return vehicles(self.roads, self.highways, self.args)[0].xy

    def test_rural_traffic_tapers_with_distance_from_buildings(self):
        self.args.lighting = Lighting(realism=True)
        # Only the western half of the road has buildings.
        centres = cKDTree([(x, 20) for x in range(0, 50000, 10)])
        cars = vehicles(self.roads, self.highways, self.args, centres)[0].xy
        west, east = np.sum(cars[:, 0] < 49000), np.sum(cars[:, 0] > 51000)
        self.assertGreater(west, 3 * east)
        self.assertGreater(east, 0)
        self.args.traffic = 0
        self.assertFalse(len(vehicles(self.roads, self.highways, self.args, centres)[0].xy))

    def test_lulls_span_multiple_blocks(self):
        gaps = np.diff(np.sort(self.headlights()[:, 0]))
        self.args.variation = 0
        independent = np.diff(np.sort(self.headlights()[:, 0]))
        self.assertGreater(np.sum(gaps > 200), np.sum(independent > 200))
        self.assertGreater(np.sum(gaps < 20), np.sum(independent < 20))

    def test_density_and_era_preserve_existing_cars(self):
        typical = self.headlights()
        self.args.era = "led_dominant"
        np.testing.assert_array_equal(self.headlights(), typical)
        self.args.traffic = 2.5
        self.assertLess(set(map(tuple, typical)), set(map(tuple, self.headlights())))
        self.args.traffic = 0
        self.assertEqual(len(self.headlights()), 0)

    def test_duplicate_ways_do_not_double_lights(self):
        original = self.headlights()
        self.roads = self.roads.iloc[np.repeat(np.arange(len(self.roads)), 2)]
        np.testing.assert_array_equal(self.headlights(), original)

    def test_queues_form_on_opposite_approaches(self):
        signals = gpd.GeoDataFrame({"highway": ["traffic_signals"]}, geometry=[Point(100, 100)])
        headings = np.array([[1, 0], [0, 1], [-1, 0], [0, -1]])
        before = traffic_flow(100 - 10 * headings, headings, signals, self.args)
        after = traffic_flow(100 + 10 * headings, headings, signals, self.args)
        queued = before > 2
        self.assertEqual(queued.sum(), 2)
        np.testing.assert_array_equal(queued[:2], queued[2:])
        self.assertTrue(np.all(after[queued] < 0.1))


if __name__ == "__main__":
    unittest.main()
