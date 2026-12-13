"""Offline tests for the print-resolution satellite downloader."""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch

import mercantile
import numpy as np
from PIL import Image
import rasterio
import requests
from urllib3.response import HTTPResponse

import satellite_mosaic as satellite


EDMONTON = (-113.887009, 53.292340, -113.098310, 53.761180)
WORLD_SOURCE = dict(zoomMin=0, zoomMax=18, bbox=[-85, -180, 85, 180])


class MosaicTests(unittest.TestCase):
    def test_print_plan(self):
        plan = satellite.plan_mosaic(EDMONTON, 24, 24, 300)
        self.assertEqual(plan.zoom, 14)
        self.assertGreaterEqual(min(plan.width, plan.height) * 0.96, 7200)
        self.assertEqual(satellite.plan_mosaic(EDMONTON, 24, 24, 600).zoom, 15)
        self.assertEqual(satellite.plan_mosaic(EDMONTON, 24, 24, 300, zoom=13).zoom, 13)
        parts = list(satellite.regions(plan, 4096, 4096))
        self.assertEqual(len(parts), 9)
        coverage = np.zeros((plan.rows, plan.cols), dtype=int)
        for x, y, w, h in parts:
            self.assertLessEqual(max(w, h) * 256, 4096)
            i, j = x - plan.west, y - plan.north
            coverage[j : j + h, i : i + w] += 1
        np.testing.assert_array_equal(coverage, 1)

    def test_invalid_requests_rejected_before_download(self):
        for dpi in (0, -1, 30000):
            with self.assertRaises(ValueError):
                satellite.plan_mosaic(EDMONTON, 24, 24, dpi)
        with self.assertRaises(ValueError):
            satellite.plan_mosaic((-1, 82, 1, 87), 24, 24, 300)

    def test_attribution_by_bounds_and_zoom(self):
        plan = satellite.plan_mosaic(EDMONTON, 24, 24, 300)
        data = [
            dict(attribution=name, coverageAreas=[coverage])
            for name, coverage in [
                ("Global", WORLD_SOURCE),
                ("Local", dict(WORLD_SOURCE, bbox=[53, -114, 54, -113])),
                ("Outside", dict(WORLD_SOURCE, bbox=[50, -114, 52, -113])),
                ("Other zoom", dict(WORLD_SOURCE, zoomMax=12)),
                ("Global", WORLD_SOURCE),
            ]
        ]
        self.assertEqual(satellite.attribution(plan, data), "Imagery © Esri · Global · Local")

    @patch("satellite_mosaic.time.sleep")
    def test_retry_delays(self, sleep):
        with satellite.MosaicSession() as session:
            retry = session.get_adapter(satellite.SERVICE).max_retries
            response = HTTPResponse(status=429, headers={"Retry-After": "30"})
            retry = retry.increment(method="GET", response=response)
            retry.sleep(response)
            response = HTTPResponse(status=503)
            retry = retry.increment(method="GET", response=response)
            retry.sleep(response)
            retry = retry.increment(method="GET", response=response)
            retry.sleep(response)
        self.assertEqual(sleep.call_args_list, [call(30), call(4), call(8)])

    @patch("satellite_mosaic.time.sleep")
    def test_resume_and_assemble(self, sleep):
        # Four plain-colour exports. The only non-grey pixels should be the
        # single credit at lower left, never on the interior joins.
        b = mercantile.bounds(3008, 5279, 14)
        c = mercantile.bounds(3009, 5280, 14)
        plan = satellite.plan_mosaic(
            (b.west + 0.00001, c.south + 0.00001, c.east - 0.00001, b.north - 0.00001),
            1,
            1,
            100,
            14,
        )
        calls = []

        def response(session, url, **kwargs):
            result = requests.Response()
            result.status_code = 200
            result._content_consumed = True
            if url == satellite.CREDITS:
                result._content = b'{"contributors":[{"attribution":"Local","coverageAreas":[{"bbox":[-85,-180,85,180],"zoomMin":0,"zoomMax":18}]}]}'
            elif url.endswith("?f=json"):
                result._content = (
                    b'{"maxImageWidth":256,"maxImageHeight":256,"tileInfo":{"lods":[{"level":14}]}}'
                )
            else:
                self.assertEqual(url, satellite.SERVICE + "/export")
                calls.append(kwargs["params"]["bbox"])
                if len(calls) == 2:
                    raise requests.ConnectionError("interrupted")
                buf = BytesIO()
                Image.new("RGB", (256, 256), (110, 110, 110)).save(buf, format="PNG")
                result._content = buf.getvalue()
                result.headers["Content-Type"] = "image/png"
            return result

        with TemporaryDirectory() as d, patch.object(requests.Session, "get", response):
            path = Path(d) / "satellite.tif"
            with self.assertRaises(requests.ConnectionError):
                satellite.download_mosaic(plan, path, 100)
            self.assertFalse(path.exists())
            sleep.assert_called_once_with(3)
            sleep.reset_mock()
            satellite.download_mosaic(plan, path, 100)
            self.assertEqual(sleep.call_args_list, [call(3), call(3)])
            sleep.reset_mock()
            self.assertEqual(len(calls), 5)
            self.assertEqual(len(set(calls)), 4)
            self.assertEqual(calls.count(calls[0]), 1)
            with rasterio.open(path) as src:
                self.assertEqual(src.crs.to_epsg(), 4326)
                np.testing.assert_allclose(src.bounds, plan.bounds)
                self.assertIn("Local", src.tags()["ImageryCredit"])
                image = src.read()
                np.testing.assert_array_equal(image[:, :-45, :], 110)
                np.testing.assert_array_equal(image[:, :, -100:], 110)
                self.assertGreater(image[:, -45:, :200].max(), 200)
            satellite.download_mosaic(plan, path, 100)
            self.assertEqual(len(calls), 5)
            sleep.assert_not_called()
            png = Path(d) / "satellite.png"
            satellite.download_mosaic(plan, png, 100, "png")
            self.assertEqual(sleep.call_args_list, [call(3)] * 3)
            with Image.open(png) as result:
                np.testing.assert_array_equal(np.asarray(result), image.transpose(1, 2, 0))


if __name__ == "__main__":
    unittest.main()
