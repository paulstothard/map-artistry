#!/usr/bin/env python3
"""Build the curated night gallery, reusing each scene across lighting eras."""

import argparse
from pathlib import Path

from PIL import Image

from night_config import read_yaml
from night_simulation import load_scene, location_name, parse_args, render_view, save_image

ROOT = Path(__file__).resolve().parents[1] / "examples"
CITIES = read_yaml(ROOT / "night/gallery.yaml")
ERAS = {"sodium": "sodium_dominant", "city": "mixed_retrofit", "led": "led_dominant"}


def variants(view):
    if view in ("city", "district"):
        for name, era in ERAS.items():
            suffix = name if view == "city" else "district-" + name
            yield suffix, era, []
    elif view == "traffic":
        for name, density in [("light", 0.15), ("normal", 1), ("heavy", 2.5)]:
            yield name + "-traffic", "mixed_retrofit", ["--traffic", str(density)]
    elif view == "time":
        for name, hour in [("evening", 21), ("late", 3)]:
            yield name, "mixed_retrofit", ["--hour", str(hour)]
    else:
        # Standalone views use the lighting era selected in their overlay.
        yield view, None, []


def build_view(city, view, options):
    entry = CITIES[city]
    argv = [entry["region"], "--workspace", str(ROOT)]
    settings = {"width": 24, "height": 15 if view == "traffic" else 24, "dpi": 150}
    settings.update(entry["views"][view])
    # A requested crop takes precedence over the workspace's last camera view.
    for key, value in settings.items():
        if key == "lighting":
            value = ROOT / "night" / value
        argv.append(f"--{key.replace('_', '-')}={value}")
    if options.osm_file:
        argv.extend(["--osm-file", str(options.osm_file)])
    prefix = f"{location_name(entry['region'])}-night-simulation"
    scene = None
    scene_hour = None
    matched = 0
    for suffix, era, overrides in variants(view):
        if options.era and (era or parse_args(argv).era) != options.era:
            continue
        matched += 1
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
        rebuild = options.force or not output.exists()
        era_args = ["--era", era] if era else []
        args = parse_args([*argv, *era_args, *overrides], build=rebuild)
        if rebuild:
            if scene is None or args.hour != scene_hour:
                scene, background = load_scene(args, tuple(entry["bounds"]))
                scene_hour = args.hour
            image = render_view(scene, background, args)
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
    return matched


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-f", "--force", action="store_true")
    parser.add_argument("--city", choices=CITIES)
    views = sorted({view for entry in CITIES.values() for view in entry["views"]})
    parser.add_argument("--view", choices=views)
    parser.add_argument("--era", choices=ERAS.values())
    parser.add_argument("--osm-file", type=Path, help="Local extract for --city")
    options = parser.parse_args()
    if options.osm_file and not options.city:
        parser.error("Choose --city when using a local extract")
    selected = 0
    for city in CITIES:
        if options.city and options.city != city:
            continue
        for view in CITIES[city]["views"]:
            if options.view and view != options.view:
                continue
            selected += build_view(city, view, options)
    if not selected:
        parser.error("No night examples match these filters")


if __name__ == "__main__":
    main()
