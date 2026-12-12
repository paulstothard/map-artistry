#!/usr/bin/env python3
"""Build the curated night gallery, reusing each scene across lighting eras."""

import argparse
from copy import copy
from pathlib import Path

from PIL import Image

from night_data import load_view
from night_simulation import parse_args, prepare_scene, render, save_image

ROOT = Path(__file__).resolve().parents[1] / "examples"
# Original example bounds (west, south, east, north) also allow regeneration
# from a local extract on a clean checkout with no standard map downloads.
CITIES = {
    "edmonton": (
        "Edmonton, AB",
        (-113.887009, 53.292340, -113.098310, 53.761180),
        "53.536,-113.502",
        14,
    ),
    "vancouver": (
        "Vancouver, BC",
        (-123.293780, 49.146808, -122.954423, 49.368294),
        "49.283,-123.119",
        10,
    ),
    "san-francisco": (
        "San Francisco, CA",
        (-123.230657, 37.387450, -122.224625, 38.182532),
        "37.786,-122.417",
        14,
    ),
    "cape-town": (
        "Cape Town, South Africa",
        (18.170254, -34.133746, 18.664186, -33.723915),
        None,
        None,
    ),
    "banff": ("Banff, AB", (-115.665393, 51.116337, -115.470809, 51.238324), None, None),
}
ERAS = {"sodium": "sodium_dominant", "city": "mixed_retrofit", "led": "led_dominant"}


def variants(view):
    if view in ("city", "district"):
        for name, era in ERAS.items():
            suffix = name if view == "city" else "district-" + name
            yield suffix, era, 21, 1
    elif view == "traffic":
        for name, density in [("light", 0.15), ("normal", 1), ("heavy", 2.5)]:
            yield name + "-traffic", "mixed_retrofit", 21, density
    else:
        for name, hour in [("evening", 21), ("late", 3)]:
            yield name, "mixed_retrofit", hour, 1


def build_view(city, view, options):
    region, bounds, center, span = CITIES[city]
    base = parse_args([region, "--width", "24", "--height", "24", "--dpi", "150"])
    base.workspace = ROOT
    if city == "cape-town":
        base.driving_side = "left"
    if view == "city":
        base.span_km = "region"
        base.exposure = 2.5
    elif view == "district":
        base.center, base.span_km = center, span
        base.exposure = 1.55
    elif view == "traffic":
        base.center, base.span_km = "53.532,-113.509", 1.4
        base.height = 15
    else:
        base.center, base.span_km = "53.536,-113.502", 5
        base.exposure = 1.35
    prefix = f"{base.location}-night-simulation"
    scene = None
    scene_hour = None
    for suffix, era, hour, traffic in variants(view):
        if options.era and era != options.era:
            continue
        args = copy(base)
        args.era, args.hour, args.traffic = era, hour, traffic
        filename = f"{prefix}-{suffix}.png"
        output = ROOT / "output" / prefix / filename
        full, thumb = ROOT / "full" / filename, ROOT / "thumbnails" / filename
        if (
            not options.force
            and full.exists()
            and thumb.exists()
            and (
                not output.exists()
                or output.stat().st_mtime_ns
                <= min(full.stat().st_mtime_ns, thumb.stat().st_mtime_ns)
            )
        ):
            print(f"Skipping {filename}")
            continue
        print(f"Rendering {filename}", flush=True)
        if options.force or not output.exists():
            if scene is None or args.hour != scene_hour:
                layers, extent = load_view(
                    ROOT,
                    args.location,
                    region,
                    args.center,
                    args.span_km,
                    args.width / args.height,
                    options.osm_file,
                    bounds,
                )
                if not len(layers["building"]) or not len(layers["highway"]):
                    raise ValueError(f"Missing detailed OSM roads or buildings for {region}")
                scene = prepare_scene(layers, extent, args)
                scene_hour = args.hour
                del layers
            image = render(scene, args)
            output.parent.mkdir(parents=True, exist_ok=True)
            save_image(image, output, args)
        else:
            image = Image.open(output)
        for path, width in [(full, 1200), (thumb, 400)]:
            path.parent.mkdir(parents=True, exist_ok=True)
            preview = image.resize(
                (width, round(width * image.height / image.width)), Image.Resampling.LANCZOS
            )
            save_image(preview, path, args)
        image.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-f", "--force", action="store_true")
    parser.add_argument("--city", choices=CITIES)
    parser.add_argument("--view", choices=["city", "district", "traffic", "time"])
    parser.add_argument("--era", choices=ERAS.values())
    parser.add_argument("--osm-file", type=Path, help="Local extract for --city")
    options = parser.parse_args()
    if options.osm_file and not options.city:
        parser.error("Choose --city when using a local extract")
    selected = 0
    for city in CITIES:
        if options.city and options.city != city:
            continue
        views = ["city"]
        if CITIES[city][2]:
            views.append("district")
        if city == "edmonton":
            views.extend(["traffic", "time"])
        for view in views:
            if options.view and view != options.view:
                continue
            if options.era and options.era != "mixed_retrofit" and view in ("traffic", "time"):
                continue
            selected += 1
            build_view(city, view, options)
    if not selected:
        parser.error("No night examples match these filters")


if __name__ == "__main__":
    main()
