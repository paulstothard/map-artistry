"""Offline checks for the original map and GPX workflows."""

from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import geopandas as gpd
import numpy as np
from shapely.geometry import box

from geojson_bounds import apply_primary_segment_clip

config = import_module("generate-config")
merge = import_module("merge-config")
renderer = import_module("generate-map")


class MapConfigTests(unittest.TestCase):
    def test_all_standard_schemes_load(self):
        folder = Path(__file__).resolve().parents[1] / "schemes"
        schemes = config.load_schemes(folder)
        self.assertEqual(set(schemes), {p.stem for p in folder.glob("*.yaml")})
        for name, scheme in schemes.items():
            with self.subTest(scheme=name):
                self.assertEqual(scheme["map"]["scheme"], name)
                self.assertIn("fc", scheme["map"]["background"])

    def test_overlay_changes_only_known_layers_and_preserves_base(self):
        base = {"layers": {"water": {"default": {"fc": "blue", "alpha": 1}}}}
        overlay = {"layers": {"water": {"default": {"alpha": 0.4}}, "missing": {}}}
        warnings = []
        result = merge.deep_merge(base, overlay, warnings)
        self.assertEqual(result["layers"], {"water": {"default": {"fc": "blue", "alpha": 0.4}}})
        self.assertEqual(base["layers"]["water"]["default"]["alpha"], 1)
        self.assertIn("missing", warnings[0])
        self.assertEqual(merge.validate_layers(result), [])
        self.assertTrue(merge.validate_layers({"layers": {"water": {}}}))

    def test_antimeridian_clips_to_side_containing_centre(self):
        area = gpd.GeoDataFrame(
            {"bbox": ["[0, 5, 170, -178]"] * 2, "center_lon": -179},
            geometry=[box(170, 0, 180, 5), box(-180, 0, -178, 5)],
            crs=4326,
        )
        clipped, bounds, split = apply_primary_segment_clip(area)
        self.assertTrue(split)
        self.assertEqual(bounds, (-180, 0, -178, 5))
        np.testing.assert_array_equal(clipped.total_bounds, bounds)


class RouteTests(unittest.TestCase):
    def test_gpx_resampling_preserves_endpoints_and_original_stats(self):
        with TemporaryDirectory() as folder:
            gpx = Path(folder) / "track.gpx"
            gpx.write_text(
                """<gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>
                <trkpt lat="0" lon="0"><ele>100</ele></trkpt>
                <trkpt lat="0" lon="0.01"><ele>150</ele></trkpt>
                <trkpt lat="0.01" lon="0.01"><ele>120</ele></trkpt>
            </trkseg></trk></gpx>"""
            )
            # The two-point display omits the turn and summit.
            coords, heights, km, gain = renderer._load_gpx_route_coords(
                gpx, {"num_points": 2, "min_points": 2}
            )
        self.assertEqual(coords, [(0, 0), (0.01, 0.01)])
        np.testing.assert_array_equal(heights, [100, 120])
        self.assertAlmostEqual(km, 2.224, places=3)
        self.assertEqual(gain, 50)

    def test_panel_preserves_supplied_stats_and_fills_missing_gain(self):
        items = config._parse_text_stats(["9 km||DISTANCE;;45 min||TIME"])
        cfg = {"map": {"info_panel": {"elements": [{"type": "stats", "items": items}]}}}
        renderer._ensure_route_stats_in_panel(cfg, "10 km", "230 m")
        self.assertEqual(renderer._extract_supplied_stats(cfg), ("9 km", "230 m"))
        self.assertEqual(items[1], {"value": "45 min", "label": "TIME"})
        self.assertEqual(len(items), 3)

    def test_units_and_explicit_override(self):
        self.assertEqual(renderer._select_route_units("auto", "US")[0], "imperial")
        self.assertEqual(renderer._select_route_units("auto", "CA")[0], "metric")
        self.assertEqual(renderer._select_route_units("metric", "US")[0], "metric")
        self.assertEqual(renderer._format_route_distance(10, "imperial"), "6 mi")
        self.assertEqual(renderer._format_route_elev_gain(100, "imperial"), "350 ft")

    def test_fixed_profile_clips_extremes_and_flat_auto_is_finite(self):
        scale = {"scale": {"mode": "fixed", "min_m": 100, "max_m": 300}}
        normalize = renderer._normalize_route_elevation_profile
        np.testing.assert_allclose(normalize(np.array([0, 150, 400]), scale), [0, 0.25, 1])
        np.testing.assert_array_equal(normalize(np.array([40, 40]), {}), [0, 0])
