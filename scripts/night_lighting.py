"""Optional night photography settings, road lighting and building accents."""

from dataclasses import dataclass
from pathlib import Path

import networkx as nx
import numpy as np
import shapely
import yaml
from pyproj import Transformer


@dataclass(frozen=True)
class RoadLighting:
    names: tuple[str, ...]
    power: float = 1
    ramp_power: float | None = None
    colour: str | None = None


@dataclass(frozen=True)
class LandmarkLighting:
    label: str
    at: tuple[float, float]
    colours: tuple[str, ...]
    power: float = 1
    spacing: float = 6
    facing: float | None = None
    spread: float = 2


@dataclass(frozen=True)
class Lighting:
    saturation: float = 1
    district_metres: float = 610
    roads: tuple[RoadLighting, ...] = ()
    landmarks: tuple[LandmarkLighting, ...] = ()


def read_lighting(path: Path, colours):
    """Validate the opt-in settings before reading any map data."""
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as error:
        raise ValueError(f"Cannot read lighting settings: {error}") from error

    def check_keys(entry, allowed):
        if not isinstance(entry, dict) or entry.keys() - set(allowed):
            raise ValueError(f"Expected a mapping with keys {', '.join(allowed)}")

    def number(entry, key, default, low, high):
        value = entry.get(key, default)
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError(f"{key} must be between {low} and {high}")
        return value

    check_keys(data, ["saturation", "district_metres", "roads", "landmarks"])
    rules = []
    if not isinstance(data.get("roads", []), list):
        raise ValueError("roads must be a list")
    for entry in data.get("roads", []):
        check_keys(entry, ["names", "power", "ramp_power", "colour"])
        names = entry.get("names")
        if (
            not isinstance(names, list)
            or not names
            or not all(isinstance(s, str) and s.strip() for s in names)
        ):
            raise ValueError("Each road needs a list of nonempty names")
        colour = entry.get("colour")
        if colour is not None and (not isinstance(colour, str) or colour not in colours):
            raise ValueError(f"Unknown road light colour: {colour}")
        rules.append(
            RoadLighting(
                tuple(s.strip().casefold() for s in names),
                number(entry, "power", 1, 0, 20),
                number(entry, "ramp_power", 1, 0, 20) if "ramp_power" in entry else None,
                colour,
            )
        )
    landmarks = []
    if not isinstance(data.get("landmarks", []), list):
        raise ValueError("landmarks must be a list")
    for entry in data.get("landmarks", []):
        check_keys(entry, ["label", "at", "colours", "power", "spacing", "facing", "spread"])
        at = entry.get("at")
        if (
            not isinstance(at, list)
            or len(at) != 2
            or not all(
                type(v) in (int, float) and abs(v) <= limit for v, limit in zip(at, (90, 180))
            )
        ):
            raise ValueError("Each landmark needs at: [latitude, longitude]")
        palette = entry.get("colours")
        if (
            not isinstance(palette, list)
            or not palette
            or not all(isinstance(c, str) and c in colours for c in palette)
        ):
            raise ValueError("Choose landmark colours from " + ", ".join(colours))
        landmarks.append(
            LandmarkLighting(
                str(entry.get("label", at)),
                tuple(at),
                tuple(palette),
                number(entry, "power", 1, 0, 20),
                number(entry, "spacing", 6, 1, 100),
                number(entry, "facing", 0, 0, 360) if "facing" in entry else None,
                number(entry, "spread", 2, 0, 20),
            )
        )
    return Lighting(
        number(data, "saturation", 1, 0, 3),
        number(data, "district_metres", 610, 50, 10000),
        tuple(rules),
        tuple(landmarks),
    )


def landmark_footprints(buildings, rules):
    """Match one polygon per anchor, even when parts share a name or OSM ID."""
    if not rules or buildings.empty:
        return
    project = Transformer.from_crs(4326, buildings.crs, always_xy=True)
    for rule in rules:
        lat, lon = rule.at
        x, y = project.transform(lon, lat)
        matches = buildings[shapely.contains_xy(buildings.geometry.values, x, y)]
        matches = matches.drop_duplicates("geometry")
        if len(matches) != 1:
            print(f"Skipping {rule.label}: {len(matches)} matching footprints in view")
            continue
        row = matches.iloc[0]
        if row.get("lit") == "no":
            continue
        yield rule, row.geometry


def road_lighting(roads, rules):
    """Follow only linked slip roads from actual junctions, never a proximity buffer."""
    power = np.ones(len(roads))
    colour = np.full(len(roads), "", dtype=object)
    ramp = np.zeros(len(roads), dtype=bool)
    if roads.empty:
        return power, colour, ramp
    names = roads.street.str.strip().str.casefold()
    links = roads.highway.str.endswith("_link", na=False).to_numpy(dtype=bool)
    eligible = ((roads.lighting != "no") & (roads.kind != "path")).to_numpy(dtype=bool)
    graph = nx.Graph()
    ends = {}
    for i in np.flatnonzero(links & eligible):
        line = roads.geometry.iloc[i]
        a, b = line.coords[0][:2], line.coords[-1][:2]
        ends[i] = (a, b)
        graph.add_edge(a, b, weight=line.length)
    for rule in rules:
        main = names.isin(rule.names).to_numpy(dtype=bool) & eligible & ~links
        if not main.any():
            print(f"No eligible road in view for {', '.join(rule.names)}")
            continue
        junctions = (
            set(map(tuple, shapely.get_coordinates(roads.geometry.values[main]))) & graph.nodes
        )
        selected = []
        if junctions and rule.ramp_power is not None:
            # Ramp chains can be split at curves or merges. Bound traversal
            # by distance along the links so it stops within the interchange.
            lengths = nx.multi_source_dijkstra_path_length(graph, junctions, cutoff=1500)
            selected = [i for i, (a, b) in ends.items() if a in lengths or b in lengths]
            ramp[selected] = True
            power[selected] = rule.ramp_power
            colour[selected] = rule.colour or ""
        power[main] = rule.power
        colour[main] = rule.colour or ""
        print(
            f"{rule.names[0]}: {main.sum()} road segments and {len(selected)} ramp segments",
            flush=True,
        )
    return power, colour, ramp
