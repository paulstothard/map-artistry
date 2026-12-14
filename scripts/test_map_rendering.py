"""Small offline maps rendered through the standard scheme and overlay workflow."""

from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
import unittest
from unittest.mock import patch

import geopandas as gpd
import numpy as np
from PIL import Image, ImageChops
import rasterio
from rasterio.transform import from_bounds
from shapely.geometry import LineString, Polygon
import yaml

config = import_module("generate-config")
merge = import_module("merge-config")
renderer = import_module("generate-map")
REFERENCES = Path(__file__).with_name("reference_maps")


class MapRenderingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        schemes = config.load_schemes(Path(__file__).resolve().parents[1] / "schemes")
        settings = patch.object(config, "DESIGN_SETTINGS", schemes)
        settings.start()
        cls.addClassCleanup(settings.stop)

        # The angled corner exercises clipping. The river crosses both roads.
        cls.area = cls.root / "area.geojson"
        border = Polygon([(0, 0), (12, 0), (12, 5), (8, 8), (0, 8)])
        gpd.GeoDataFrame(geometry=[border], crs=4326).to_file(cls.area)
        river = LineString([(-1, 6), (3, 4), (6, 5), (8, 2), (13, 3)]).buffer(0.45)
        water, roads = cls.root / "water.gpkg", cls.root / "highway.gpkg"
        gpd.GeoDataFrame(geometry=[river], crs=4326).to_file(water)
        gpd.GeoDataFrame(
            {"highway": ["motorway", "residential"]},
            geometry=[LineString([(1, 0), (9, 8)]), LineString([(0, 2), (12, 6)])],
            crs=4326,
        ).to_file(roads)
        cls.layers = [water, roads]

    def raster(self, name, bands):
        path = self.root / name
        count, height, width = bands.shape
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            width=width,
            height=height,
            count=count,
            dtype=bands.dtype,
            crs="EPSG:4326",
            transform=from_bounds(0, 0, 12, 8, width, height),
        ) as dst:
            dst.write(bands)
        return path

    def check_map(self, scheme, overlay=None, **options):
        path = self.root / "map.yaml"
        config.generate_yaml(self.layers, self.area, path, scheme_name=scheme, **options)
        cfg = merge.deep_merge(yaml.safe_load(path.read_text()), overlay or {})
        # Use a font bundled with Matplotlib regardless of local Inter installation.
        for element in cfg["map"]["info_panel"]["elements"]:
            element["font"] = "DejaVu Sans"
        path.write_text(yaml.safe_dump(cfg))
        output = self.root / f"{scheme}.png"
        renderer.draw_map_from_config(path, self.area, output, width=4, height=3, dpi=90)
        with Image.open(output) as image:
            actual = image.convert("RGB")
        self.assert_matches_reference(actual, output.name)

    def assert_matches_reference(self, actual, name):
        reference = REFERENCES / name
        diff = None
        reason = "missing reference"
        if reference.exists():
            with Image.open(reference) as expected:
                reason = f"expected {expected.size}, got {actual.size}"
                if actual.size == expected.size:
                    diff = ImageChops.difference(actual, expected.convert("RGB"))

        if diff is not None:
            # Allow small rounding and antialiasing differences across platforms.
            pixels = np.asarray(diff)
            changed = np.mean(pixels.max(axis=2) > 12)
            if changed <= 0.0025 and pixels.mean() <= 0.5:
                return
            reason = f"{changed:.2%} of pixels changed by >12, mean error {pixels.mean():.3f}"

        review = Path(mkdtemp(prefix="map-artistry-"))
        actual.save(review / name)
        if diff is not None:
            diff.save(review / "difference.png")
        self.fail(f"{reference}: {reason}. Review images in {review}")

    def test_vector_exports(self):
        path = self.root / "export.yaml"
        config.generate_yaml(self.layers, self.area, path, scheme_name="coral")
        for fmt, signature in (("pdf", b"%PDF-"), ("svg", b"<svg")):
            with self.subTest(fmt=fmt):
                output = self.root / f"map.{fmt}"
                renderer.draw_map_from_config(path, self.area, output, 4, 3, 90, fmt=fmt)
                self.assertIn(signature, output.read_bytes()[:512])

    def test_route_and_frame(self):
        route = self.root / "route.gpx"
        route.write_text(
            """<gpx><trk><trkseg>
            <trkpt lon="2" lat="1.6"><ele>50</ele></trkpt>
            <trkpt lon="4" lat="5.8"><ele>310</ele></trkpt>
            <trkpt lon="7" lat="3"><ele>120</ele></trkpt>
            <trkpt lon="10" lat="5"><ele>190</ele></trkpt>
        </trkseg></trk></gpx>"""
        )
        self.check_map("coral", route_gpx=route, enable_text=True, text_title="River loop")

    def test_terrain_and_water(self):
        y, x = np.mgrid[-2:2:64j, -3:3:96j]
        hills = 900 * np.exp(-((x + 1) ** 2 + y**2)) + 300 * np.cos(2 * x - y)
        self.check_map("natural", dem_path=self.raster("dem.tif", hills[None].astype("float32")))

    def test_satellite_alignment_and_opacity(self):
        y, x = np.mgrid[:32, :48]
        bands = np.array([4 * x, 7 * y, 60 + 80 * ((x // 8 + y // 8) % 2)], dtype="uint8")
        self.check_map(
            "satellite",
            satellite=self.raster("satellite.tif", bands),
            overlay={
                "map": {"satellite": {"alpha": 0.7}},
                "layers": {"water": {"default": {"alpha": 0.55}}},
            },
        )
