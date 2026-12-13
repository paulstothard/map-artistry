"""Build the night underlay with the standard map configuration and renderer."""

from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from PIL import Image
from pyproj import Transformer


def render_background(args, crs, bounds):
    area = args.workspace / "downloads" / "regions" / args.location / "area.geojson"
    final = args.config_path
    settings = yaml.safe_load(final.read_text())["map"]
    if not area.is_file() or not (settings.get("dem") or settings.get("satellite", {}).get("path")):
        raise ValueError(
            f"Background needs area.geojson and satellite.tif or dem.tif in {area.parent}"
        )
    if settings.get("info_panel", {}).get("enabled") or settings.get("frame", {}).get("enabled"):
        raise ValueError(
            "Disable the frame and info panel to align the background with the lights."
        )
    opacity = settings["night_background_opacity"]
    if not opacity:
        return None, opacity

    view = None
    if args.span_km != "region":
        view = Transformer.from_crs(crs, 4326, always_xy=True).transform_bounds(*bounds)
    with TemporaryDirectory() as folder:
        path = Path(folder) / "background.png"
        import_module("generate-map").draw_map_from_config(
            final, area, path, args.width, args.height, args.dpi, view_bounds=view
        )
        with Image.open(path) as image:
            size = round(args.width * args.dpi), round(args.height * args.dpi)
            background = image.convert("RGB")
            if image.size != size:
                background = background.resize(size, Image.Resampling.LANCZOS)
            satellite = settings.get("satellite", {})
            if (
                satellite.get("path")
                and satellite.get("visible", True)
                and satellite.get("alpha", 1)
            ):
                background.info["Imagery"] = "Esri World Imagery and contributors"
            return background, opacity
