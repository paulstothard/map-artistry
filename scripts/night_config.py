"""Apply the workspace overlay and explicit build-night overrides to the map scheme."""

from importlib import import_module
from pathlib import Path
import subprocess
import sys

import yaml

from night_lighting import parse_lighting

SCHEMES = Path(__file__).resolve().parents[1] / "schemes" / "night-simulation"
MERGE = import_module("merge-config")


def read_yaml(path):
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"Cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected a mapping in {path}")
    return data


def generate_base(args, base):
    # A standalone OSM extract needs no region boundary or raster layers.
    data = args.workspace / "downloads" / "regions" / args.location
    area, satellite, dem = data / "area.geojson", data / "satellite.tif", data / "dem.tif"
    if base is None or not area.is_file() or not (satellite.is_file() or dem.is_file()):
        scheme = read_yaml(SCHEMES / "night-simulation.yaml")
        config = {"map": scheme["map"], "layers": {}}
        if base is not None:
            base.write_text(yaml.safe_dump(config, sort_keys=False))
        return config

    subprocess.run(
        [
            sys.executable,
            Path(__file__).with_name("generate-config.py"),
            *sorted((data / "layers").glob("*.gpkg")),
            "--geojson",
            area,
            "--output",
            base,
            "--schemes-dir",
            SCHEMES,
            "--scheme",
            "night-simulation",
            *(["--dem", dem] if dem.is_file() else []),
            *(["--satellite", satellite] if satellite.is_file() else []),
        ],
        check=True,
    )
    return read_yaml(base)


def configure(args, colours, *, build):
    """Resolve the scheme, location overlay, optional preset and explicit CLI values in order."""
    folder = args.workspace / "configs"
    prefix = f"{args.location}-night-simulation"
    if build:
        folder.mkdir(parents=True, exist_ok=True)
    config = generate_base(args, folder / f"{prefix}-base.yaml" if build else None)

    warnings = []
    legacy = folder / f"{args.location}-night-background-overlay.yaml"
    overlay = folder / f"{prefix}-overlay.yaml"
    paths = [path for path in (legacy, overlay) if path.is_file()]
    if args.lighting_path:
        paths.append(args.lighting_path)
    for path in paths:
        overrides = read_yaml(path)
        if path == args.lighting_path and "map" not in overrides and "layers" not in overrides:
            # The first release accepted a flat file of lighting rules.
            overrides = {"map": {"night_simulation": overrides}}
        if overrides.keys() - {"map", "layers"}:
            raise ValueError(f"Expected map or layers in {path}")
        config = MERGE.deep_merge(config, overrides, warnings)
    issues = MERGE.validate_layers(config)
    if issues:
        raise ValueError(", ".join(issues))
    if build:
        for warning in warnings:
            print(warning)

    settings = config["map"]
    if not isinstance(settings, dict) or not isinstance(settings.get("night_simulation"), dict):
        raise ValueError("map.night_simulation must be a mapping")
    night = settings["night_simulation"]
    options = (
        "center",
        "span_km",
        "era",
        "hour",
        "traffic",
        "driving_side",
        "seed",
        "exposure",
        "variation",
        "haze",
        "spacing",
        "led_kelvin",
        "background",
    )
    # A region view supersedes the centre of a previous close-up.
    if args.span_km == "region" and args.center is None:
        night["center"] = None
    for key in options:
        if getattr(args, key) is not None:
            night[key] = getattr(args, key)
        if key not in night:
            raise ValueError(f"Missing map.night_simulation.{key}")
        setattr(args, key, night[key])

    if args.background_opacity is not None:
        settings["night_background_opacity"] = args.background_opacity
    args.background_opacity = settings["night_background_opacity"]
    if not isinstance(night.get("christmas"), dict):
        raise ValueError("map.night_simulation.christmas must be a mapping")
    if args.christmas:
        night["christmas"]["enabled"] = True
    args.christmas = night["christmas"]["enabled"]
    if type(args.background) is not bool or type(args.christmas) is not bool:
        raise ValueError("background and christmas.enabled must be true or false")
    rules = {k: v for k, v in night.items() if k not in options}
    rules["christmas"] = {k: v for k, v in night["christmas"].items() if k != "enabled"}
    args.lighting = parse_lighting(rules, colours)
    # Geometry uses the local elevation file even when hillshading is off.
    args.dem_path = Path(
        settings.get("dem") or args.workspace / "downloads" / "regions" / args.location / "dem.tif"
    )
    args.config_path = folder / f"{prefix}-final.yaml"
    return config
