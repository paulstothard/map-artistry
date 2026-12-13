# Copyright (c) 2026 Paul Stothard
# SPDX-License-Identifier: MIT
"""Print-resolution Esri World Imagery using aligned Export Map requests."""

from dataclasses import dataclass
import hashlib
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import textwrap
import time

from matplotlib import font_manager
import mercantile
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import rasterio
from rasterio.shutil import copy as copy_raster
from rasterio.transform import from_bounds
from rasterio.warp import reproject, Resampling, transform_bounds
from rasterio.windows import Window
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

SERVICE = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer"
CREDITS = "https://static.arcgis.com/attribution/World_Imagery?f=json"
WORLD = 2 * math.pi * 6378137
TILE = 256
# Software guardrail for accidental oversized jobs, separate from service limits.
MAX_PIXELS = 500_000_000
EXPORT_INTERVAL = 3.0
TIFF = dict(
    driver="GTiff",
    count=3,
    dtype="uint8",
    tiled=True,
    blockxsize=512,
    blockysize=512,
    BIGTIFF="IF_SAFER",
)


class MosaicRetry(Retry):
    """Space retries even when the first backoff would be zero."""

    def sleep(self, response=None):
        delay = self.get_retry_after(response) if response is not None else None
        time.sleep(max(EXPORT_INTERVAL, self.get_backoff_time(), delay or 0))


class MosaicSession(requests.Session):
    """One sequential export stream per mosaic."""

    def __init__(self):
        super().__init__()
        self.headers["User-Agent"] = "Map-Artistry/1.0 (static map)"
        retry = MosaicRetry(total=3, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504))
        self.mount("https://", HTTPAdapter(max_retries=retry))
        self._started_exports = False

    def export(self, params):
        if self._started_exports:
            time.sleep(EXPORT_INTERVAL)
        self._started_exports = True
        return self.get(SERVICE + "/export", params=params, timeout=(10, 120), stream=True)


@dataclass(frozen=True)
class Plan:
    bounds: tuple
    zoom: int
    width: int
    height: int
    west: int
    north: int
    cols: int
    rows: int

    @property
    def key(self):
        return hashlib.sha256(repr(self).encode()).hexdigest()[:20]


def plan_mosaic(bounds, width, height, dpi, zoom=None):
    """Match print pixels on both axes, accounting for the existing 2% inset."""
    bounds = tuple(map(float, bounds))
    w, s, e, n = bounds
    if not (-180 <= w < e <= 180 and -85.051129 <= s < n <= 85.051129):
        raise ValueError("The extent must fit within Web Mercator")
    if not all(math.isfinite(v) and v > 0 for v in (width, height, dpi)):
        raise ValueError("Print dimensions and DPI must be positive and finite")
    x0, y0, x1, y1 = transform_bounds(4326, 3857, *bounds)
    dx, dy = x1 - x0, y1 - y0
    if zoom is None:
        scale = max(width * dpi / dx, height * dpi / dy) / 0.96
        zoom = max(0, math.ceil(math.log2(scale * WORLD / TILE)))
    if not 0 <= zoom <= 23:
        raise ValueError("Zoom outside World Imagery range (0–23). Reduce the requested DPI.")
    resolution = WORLD / (TILE * 2**zoom)
    nx, ny = math.ceil(dx / resolution), math.ceil(dy / resolution)
    if nx * ny > MAX_PIXELS:
        raise ValueError(f"Zoom {zoom} would produce {nx} × {ny} pixels. Reduce DPI or zoom.")
    first = mercantile.tile(w, n, zoom)
    last = mercantile.tile(e, s, zoom)
    return Plan(bounds, zoom, nx, ny, first.x, first.y, last.x - first.x + 1, last.y - first.y + 1)


def splits(count, limit):
    """Balance integer tile spans, avoiding slivers at the last edge."""
    groups = math.ceil(count / limit)
    for i in range(groups):
        start = i * count // groups
        yield start, (i + 1) * count // groups - start


def regions(plan, max_width, max_height):
    cols, rows = max_width // TILE, max_height // TILE
    if min(cols, rows) < 1:
        raise ValueError("Export Map dimensions are smaller than one tile")
    for j, h in splits(plan.rows, rows):
        for i, w in splits(plan.cols, cols):
            yield plan.west + i, plan.north + j, w, h


def extent(x, y, w, h, zoom):
    left, _, _, top = mercantile.xy_bounds(x, y, zoom)
    _, bottom, right, _ = mercantile.xy_bounds(x + w - 1, y + h - 1, zoom)
    return left, bottom, right, top


def attribution(plan, contributors):
    west, south, east, north = plan.bounds
    sources = ["Esri"]
    for item in contributors:
        for area in item["coverageAreas"]:
            s, w, n, e = area["bbox"]
            if (
                area["zoomMin"] <= plan.zoom <= area["zoomMax"]
                and s < north
                and n > south
                and w < east
                and e > west
            ):
                sources.append(item["attribution"])
                break
    if len(sources) == 1:
        raise ValueError("No imagery credits found for the requested extent and zoom")
    return "Imagery © " + " · ".join(dict.fromkeys(sources))


def get_json(session, url):
    response = session.get(url, timeout=(10, 45))
    response.raise_for_status()
    data = response.json()
    if "error" in data:
        raise ValueError(f"Esri: {data['error']}")
    return data


def read_part(path, expected):
    with Image.open(path) as im:
        if im.size != expected or im.format != "PNG":
            raise ValueError(f"Expected a {expected} PNG, received {im.size} {im.format}")
        return np.asarray(im.convert("RGB")).transpose(2, 0, 1)


def fetch_part(session, folder, z, part):
    x, y, w, h = part
    path = folder / f"{z}-{x}-{y}-{w}-{h}.png"
    size = (w * TILE, h * TILE)
    if path.exists():
        try:
            return read_part(path, size)
        except (OSError, ValueError):
            path.unlink()
    params = dict(
        bbox=",".join(map(str, extent(*part, z))),
        bboxSR=3857,
        imageSR=3857,
        size=f"{size[0]},{size[1]}",
        format="png24",
        f="image",
    )
    temp = path.with_suffix(".part")
    with session.export(params) as response:
        response.raise_for_status()
        if not response.headers.get("Content-Type", "").startswith("image/"):
            raise ValueError(f"Esri did not return imagery: {response.text[:250]}")
        with temp.open("wb") as f:
            for chunk in response.iter_content(1024 * 128):
                f.write(chunk)
    pixels = read_part(temp, size)
    temp.replace(path)
    return pixels


def credit_image(dst, credit, dpi):
    """Typeset once on the assembled raster. Only the lower left window is read."""
    size = max(10, min(round(8 * dpi / 72), dst.width // 85))
    font = ImageFont.truetype(font_manager.findfont("DejaVu Sans"), size)
    pad = max(4, size // 2)
    width = dst.width - 4 * pad
    chars = max(1, int(width / font.getlength("m")))
    lines = textwrap.wrap(credit, width=chars, break_on_hyphens=False)
    while max(map(font.getlength, lines)) > width and chars > 1:
        chars -= 1
        lines = textwrap.wrap(credit, width=chars, break_on_hyphens=False)
    text = "\n".join(lines)
    spacing = max(2, size // 4)
    left, top, right, bottom = ImageDraw.Draw(Image.new("RGB", (1, 1))).multiline_textbbox(
        (0, 0), text, font=font, spacing=spacing
    )
    w, h = right - left + 2 * pad, bottom - top + 2 * pad
    if w + pad > dst.width or h + pad > dst.height:
        raise ValueError("Image too small for attribution. Increase the requested zoom.")
    win = Window(pad, dst.height - h - pad, w, h)
    patch = Image.fromarray(dst.read(window=win).transpose(1, 2, 0))
    draw = ImageDraw.Draw(patch, "RGBA")
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=pad // 2, fill=(10, 17, 22, 185))
    draw.multiline_text((pad - left, pad - top), text, font=font, spacing=spacing, fill="white")
    dst.write(np.asarray(patch).transpose(2, 0, 1), window=win)


def assemble(session, plan, parts, folder, scratch, dest, credit, dpi):
    full = extent(plan.west, plan.north, plan.cols, plan.rows, plan.zoom)
    cw, ch = plan.cols * TILE, plan.rows * TILE
    with rasterio.open(
        scratch, "w+", **TIFF, width=cw, height=ch, crs=3857, transform=from_bounds(*full, cw, ch)
    ) as src:
        for i, part in enumerate(parts, 1):
            x, y, w, h = part
            print(f"  Region {i}/{len(parts)} · {w*TILE} × {h*TILE}", flush=True)
            window = Window((x - plan.west) * TILE, (y - plan.north) * TILE, w * TILE, h * TILE)
            src.write(fetch_part(session, folder, plan.zoom, part), window=window)
        with rasterio.open(
            dest,
            "w+",
            **TIFF,
            width=plan.width,
            height=plan.height,
            crs=4326,
            transform=from_bounds(*plan.bounds, plan.width, plan.height),
            compress="deflate",
            predictor=2,
        ) as dst:
            reproject(
                rasterio.band(src, [1, 2, 3]),
                rasterio.band(dst, [1, 2, 3]),
                resampling=Resampling.bilinear,
                warp_mem_limit=96,
            )
            credit_image(dst, credit, dpi)
            dst.update_tags(
                ImageryCredit=credit,
                SatelliteZoom=plan.zoom,
                MosaicKey=plan.key,
                CreditDPI=dpi,
                Source=SERVICE,
            )


def download_mosaic(plan, output, dpi, fmt="geotiff"):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    print(
        f"World Imagery · zoom {plan.zoom} · {plan.width} × {plan.height} · "
        f"{plan.width*plan.height*3/2**20:.0f} MiB uncompressed RGB",
        flush=True,
    )
    if fmt == "geotiff" and output.exists():
        with rasterio.open(output) as src:
            tags = src.tags()
            if tags.get("MosaicKey") == plan.key and tags.get("CreditDPI") == str(dpi):
                print(f"Reusing {output}\n{tags['ImageryCredit']}")
                return
    with MosaicSession() as session:
        service = get_json(session, SERVICE + "?f=json")
        if plan.zoom not in [level["level"] for level in service["tileInfo"]["lods"]]:
            raise ValueError(f"World Imagery does not offer zoom {plan.zoom}")
        parts = list(regions(plan, service["maxImageWidth"], service["maxImageHeight"]))
        print(
            f"{len(parts)} Export Map requests at most, including any resumed regions", flush=True
        )
        credit = attribution(plan, get_json(session, CREDITS)["contributors"])
        print(credit, flush=True)
        # Persist only validated parts across failed runs. Never publish a half-written mosaic.
        folder = output.parent / (".satellite-parts-" + plan.key)
        folder.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=output.parent) as tmp, rasterio.Env(
            GDAL_CACHEMAX=128 * 1024**2
        ):
            dest = Path(tmp) / "result.tif"
            assemble(session, plan, parts, folder, Path(tmp) / "source.tif", dest, credit, dpi)
            if fmt == "png":
                png = Path(tmp) / "result.png"
                copy_raster(dest, png, driver="PNG", ZLEVEL=4, WRITE_METADATA_AS_TEXT="YES")
                dest = png
            dest.replace(output)
        for path in folder.glob("*.png"):
            path.unlink()
        folder.rmdir()
        print(f"Saved {output}")
