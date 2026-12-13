"""Offline checks for feature-based lighting on an unnamed synthetic map."""

import unittest

import geopandas as gpd
import numpy as np
from scipy.spatial import cKDTree
from shapely.affinity import rotate
from shapely.geometry import LineString, Point, box

from night_lighting import Lighting
from night_simulation import (
    parking_lights,
    building_lights,
    street_lights,
    Lamps,
    MERCURY,
    accent_lights,
    fixtures,
    parse_args,
    prepare_roads,
)


def features(shapes=(), **attributes):
    return gpd.GeoDataFrame(attributes, index=range(len(shapes)), geometry=list(shapes), crs=32612)


class AccentTests(unittest.TestCase):
    def setUp(self):
        self.args = parse_args(["Test"])
        self.layers = {"water": features(), "pois": features(), "special": features()}
        self.roads = prepare_roads(
            features([LineString([(0, 0), (600, 0)])], highway="primary", lit="yes", bridge="yes")
        )
        self.buildings = features()

    def sources(self):
        return accent_lights(self.layers, self.buildings, self.roads, self.args)

    def test_crossing_requires_water_and_lighting(self):
        self.assertFalse(len(self.sources()[1].xy))
        self.layers["water"] = features([box(200, -500, 400, 500)])
        points = self.sources()[1].xy
        self.assertTrue(len(points))
        self.assertTrue((np.abs(points[:, 1]) < 15).all())
        self.args.region = "Elsewhere"
        np.testing.assert_array_equal(points, self.sources()[1].xy)
        self.roads["lighting"] = "no"
        self.assertFalse(len(self.sources()[1].xy))

    def test_stadium_rim_and_high_roof(self):
        self.buildings = features(
            [box(0, 20, 200, 200), box(240, 20, 260, 40), box(300, 20, 330, 50)],
            building=["stadium", "office", "office"],
            height=[None, "450 ft", "20 m"],
        )
        fixed, decorative = self.sources()
        self.assertTrue(len(decorative.xy))
        for point in decorative.xy:
            self.assertEqual(self.buildings.geometry[0].exterior.distance(Point(point)), 0)
        self.args.hour = 3
        fixed, decorative = self.sources()
        self.assertFalse(len(decorative.xy))
        np.testing.assert_array_equal(fixed.xy, [[250, 30]])
        self.assertGreater(fixed.rgb[0, 0], fixed.rgb[0, 1])

    def test_sign_needs_street_facing_building(self):
        self.layers["pois"] = features([Point(10, 20)], amenity="theatre")
        self.assertFalse(len(self.sources()[1].xy))
        self.buildings = features([box(0, 10, 20, 30)], building="yes")
        self.assertEqual(self.sources()[1].xy[0, 1], 10)

    def test_airfield_edges_follow_mapped_pavement(self):
        self.layers["special"] = features(
            [LineString([(0, y), (300, y)]) for y in (0, 100, 200)],
            aeroway=["runway", "taxiway", "runway"],
            surface="asphalt",
            lit=["yes", "yes", "no"],
        )
        fixed, _ = self.sources()
        self.assertEqual(set(fixed.xy[:, 1]), {-22.5, 22.5, 90, 110})
        self.assertTrue(
            (fixed.rgb[fixed.xy[:, 1] > 50, 2] > fixed.rgb[fixed.xy[:, 1] > 50, 0]).all()
        )

    def test_parking_rows_follow_lot_and_dim_at_night(self):
        self.args.lighting = Lighting(realism=True)
        lot = rotate(box(0, 0, 180, 80), 30)
        pois = features([lot, box(400, 0, 600, 80)], amenity="parking", lit=["", "no"])
        evening = parking_lights(pois, self.roads, self.args)
        self.assertGreater(len(evening.xy), 3)
        self.assertTrue(all(lot.contains(Point(pt)) for pt in evening.xy))
        np.testing.assert_allclose(abs(evening.axis[:, 1]), 0.5)
        self.args.hour = 3
        late = parking_lights(pois, self.roads, self.args)
        np.testing.assert_array_equal(evening.xy, late.xy)
        self.assertTrue((late.power < evening.power).all())
        pois.loc[0, "lit"] = "yes"
        np.testing.assert_allclose(parking_lights(pois, self.roads, self.args).power, evening.power)
        self.assertFalse(len(parking_lights(features(), self.roads, self.args).xy))

    def test_facility_lights_require_evidence_and_stay_on_frontage(self):
        self.args.lighting = Lighting(realism=True)
        self.args.variation = 0
        buildings = features(
            [box(x, 10, x + 80, 70) for x in (0, 100, 200)],
            building=["warehouse", "apartments", "industrial"],
            lit=["yes", "yes", "no"],
        )
        lights = building_lights(buildings, self.roads, features(), features(), self.args, 5)
        self.assertTrue(lights.facility.any())
        self.assertTrue((lights.xy[:, 0] < 200).all())
        self.assertTrue((lights.facility == (lights.xy[:, 0] < 100)).all())
        self.assertGreater(
            lights.intensity[lights.facility].min(), lights.intensity[~lights.facility].max()
        )
        for pt in lights.xy:
            self.assertTrue(
                any(shape.exterior.distance(Point(pt)) < 1e-6 for shape in buildings.geometry)
            )

    def test_rural_lamps_taper_only_on_inferred_stretches(self):
        self.args.lighting = Lighting(realism=True)
        road = prepare_roads(features([LineString([(0, 0), (3000, 0)])], highway="primary"))
        road["developed"] = True
        centres = cKDTree([(x, 10) for x in range(0, 800, 10)])
        inferred = street_lights(features(), road, self.args, centres=centres)[1]
        self.assertGreater(
            inferred.power[inferred.xy[:, 0] < 700].mean(),
            10 * inferred.power[inferred.xy[:, 0] > 2000].mean(),
        )
        road["lighting"] = "yes"
        tagged = street_lights(features(), road, self.args, centres=centres)[1]
        np.testing.assert_allclose(tagged.power, 1.4)

    def test_mapped_colours_take_precedence(self):
        self.args.variation = 0
        group = Lamps(
            np.zeros((2, 2)),
            1,
            np.zeros((2, 2)),
            np.array(["mercury_vapour", "led"]),
            np.array(["", "blue"]),
        )
        rgb = fixtures(group, self.args).rgb
        np.testing.assert_array_equal(rgb[0], MERCURY)
        self.assertGreater(rgb[1, 2], 10 * rgb[1, 0])


if __name__ == "__main__":
    unittest.main()
