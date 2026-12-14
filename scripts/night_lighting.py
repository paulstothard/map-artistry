"""Optional night photography settings, road lighting and building accents."""

from dataclasses import dataclass
from pathlib import Path
from zlib import crc32

import networkx as nx
import numpy as np
import shapely
import yaml
from pyproj import Transformer
from scipy.spatial import cKDTree


@dataclass(frozen=True)
class RoadLighting:
    names: tuple[str, ...]
    power: float = 1
    ramp_power: float | None = None
    colour: str | None = None
    christmas_colours: tuple[str, ...] = ()
    christmas_spacing: float = 0
    ramp_colours: tuple[str, ...] = ()
    christmas_glow: float = 0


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
class ChristmasLighting:
    coverage: float = 0.7
    power: float = 1
    colours: tuple[str, ...] = ("red", "green", "blue", "yellow", "purple", "green", "red")


@dataclass(frozen=True)
class Snow:
    coverage: float = 0
    road_clearing: float = 0.85
    frozen_water: float = 0


@dataclass(frozen=True)
class Clouds:
    coverage: float = 0
    density: float = 1


@dataclass(frozen=True)
class Camera:
    tilt: float = 0
    heading: float = 0


@dataclass(frozen=True)
class Lighting:
    saturation: float = 1
    district_metres: float = 610
    roads: tuple[RoadLighting, ...] = ()
    landmarks: tuple[LandmarkLighting, ...] = ()
    christmas: ChristmasLighting = ChristmasLighting()
    realism: bool = False
    snow: Snow = Snow()
    clouds: Clouds = Clouds()
    camera: Camera = Camera()


def read_lighting(path: Path, colours):
    """Validate the opt-in settings before reading any map data."""
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as error:
        raise ValueError(f"Cannot read lighting settings: {error}") from error

    if isinstance(data, dict) and "map" in data:
        if not isinstance(data["map"], dict) or "night_simulation" not in data["map"]:
            raise ValueError("Expected map.night_simulation in lighting overlay")
        data = data["map"]["night_simulation"]
    return parse_lighting(data, colours)


def parse_lighting(data, colours):
    """Validate lighting rules from the merged map configuration."""

    def check_keys(entry, allowed):
        if not isinstance(entry, dict) or entry.keys() - set(allowed):
            raise ValueError(f"Expected a mapping with keys {', '.join(allowed)}")

    def number(entry, key, default, low, high):
        value = entry.get(key, default)
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError(f"{key} must be between {low} and {high}")
        return value

    check_keys(
        data,
        [
            "saturation",
            "district_metres",
            "roads",
            "landmarks",
            "christmas",
            "realism",
            "snow",
            "clouds",
            "camera",
        ],
    )
    if type(data.get("realism", False)) is not bool:
        raise ValueError("realism must be true or false")
    snow = data.get("snow", {})
    clouds = data.get("clouds", {})
    camera = data.get("camera", {})
    check_keys(snow, ["coverage", "road_clearing", "frozen_water"])
    check_keys(clouds, ["coverage", "density"])
    check_keys(camera, ["tilt", "heading"])
    christmas = data.get("christmas", {})
    check_keys(christmas, ["coverage", "power", "colours"])
    defaults = ChristmasLighting()

    def palette(values, label):
        if (
            not isinstance(values, list)
            or not values
            or not all(isinstance(c, str) and c in colours for c in values)
        ):
            raise ValueError(f"Choose {label} colours from " + ", ".join(colours))
        return tuple(values)

    decorations = ChristmasLighting(
        number(christmas, "coverage", defaults.coverage, 0, 1),
        number(christmas, "power", defaults.power, 0, 10),
        palette(christmas.get("colours", list(defaults.colours)), "Christmas"),
    )
    rules = []
    if not isinstance(data.get("roads", []), list):
        raise ValueError("roads must be a list")
    for entry in data.get("roads", []):
        check_keys(
            entry,
            [
                "names",
                "power",
                "ramp_power",
                "colour",
                "ramp_colours",
                "christmas_colours",
                "christmas_spacing",
                "christmas_glow",
            ],
        )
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
        for key in ("christmas_spacing", "christmas_glow"):
            if key in entry and "christmas_colours" not in entry:
                raise ValueError(f"{key} needs christmas_colours")
        if "ramp_colours" in entry and "ramp_power" not in entry:
            raise ValueError("ramp_colours needs ramp_power")
        sequence = ()
        if "christmas_colours" in entry:
            sequence = palette(entry["christmas_colours"], "Christmas streetlight")
        spacing = number(entry, "christmas_spacing", 0, 0, 10000)
        if 0 < spacing < 1:
            raise ValueError("Use at least one metre for grouped Christmas lights")
        rules.append(
            RoadLighting(
                tuple(s.strip().casefold() for s in names),
                number(entry, "power", 1, 0, 20),
                number(entry, "ramp_power", 1, 0, 20) if "ramp_power" in entry else None,
                colour,
                sequence,
                spacing,
                palette(entry["ramp_colours"], "ramp") if "ramp_colours" in entry else (),
                number(entry, "christmas_glow", 0, 0, 10),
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
        landmarks.append(
            LandmarkLighting(
                str(entry.get("label", at)),
                tuple(at),
                palette(entry.get("colours"), "landmark"),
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
        decorations,
        data.get("realism", False),
        Snow(
            number(snow, "coverage", 0, 0, 1),
            number(snow, "road_clearing", 0.85, 0, 1),
            number(snow, "frozen_water", 0, 0, 1),
        ),
        Clouds(number(clouds, "coverage", 0, 0, 1), number(clouds, "density", 1, 0, 2)),
        Camera(number(camera, "tilt", 0, 0, 60), number(camera, "heading", 0, 0, 360)),
    )


def landmark_footprints(buildings, rules, *, report=True):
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
            if report:
                print(f"Skipping {rule.label}: {len(matches)} matching footprints in view")
            continue
        row = matches.iloc[0]
        if row.get("lit") == "no":
            continue
        yield rule, row.geometry


def road_targets(roads):
    """Return eligible main road names and the links used for ramp lighting."""
    names = roads.street.str.strip().str.casefold()
    links = roads.highway.str.endswith("_link", na=False).to_numpy(dtype=bool)
    eligible = ((roads.lighting != "no") & (roads.kind != "path")).to_numpy(dtype=bool)
    return names.where(eligible & ~links), links & eligible


def interchange_colours(roads, main, selected, rule, seed):
    """Use a crossing as a common reference for the separate arms of an interchange."""
    through = roads.kind.isin(["motorway", "trunk", "primary", "secondary", "tertiary"])
    cross = roads.geometry[through & ~main & ~roads.highway.str.endswith("_link", na=False)]
    lines = roads.geometry.to_numpy()[main]
    a, b = shapely.STRtree(cross.values).query(lines, predicate="intersects")
    points = shapely.get_coordinates(shapely.intersection(lines[a], cross.to_numpy()[b]))
    colours = np.full(len(selected), rule.colour or "", dtype=object)
    if not len(points):
        return colours
    # Divided roads meet at several nearby coordinates. Merge those crossings
    # before choosing a stable installation, independent of OSM feature order.
    graph = nx.Graph()
    graph.add_nodes_from(range(len(points)))
    graph.add_edges_from(cKDTree(points).query_pairs(240))
    centres = np.array(
        [points[list(group)].mean(axis=0) for group in nx.connected_components(graph)]
    )
    palette = rule.ramp_colours
    themes = []
    for x, y in centres:
        key = f"{seed}:{round(x / 100)}:{round(y / 100)}".encode()
        themes.append(palette[crc32(key) % len(palette)])
    # Only consider ramps already reached through the link graph. A crossing
    # on its own must never light an unrelated road or a grade separation.
    ramps = roads.geometry.to_numpy()[selected]
    middle = shapely.line_interpolate_point(ramps, 0.5, normalized=True)
    distance, index = cKDTree(centres).query(shapely.get_coordinates(middle))
    near = distance < 1500
    colours[near] = np.asarray(themes)[index[near]]
    return colours


def road_lighting(roads, rules, seed=42):
    """Follow only linked slip roads from actual junctions, never a proximity buffer."""
    power = np.ones(len(roads))
    colour = np.full(len(roads), "", dtype=object)
    ramp = np.zeros(len(roads), dtype=bool)
    if roads.empty:
        return power, colour, ramp
    names, links = road_targets(roads)
    graph = nx.Graph()
    ends = {}
    for i in np.flatnonzero(links):
        line = roads.geometry.iloc[i]
        a, b = line.coords[0][:2], line.coords[-1][:2]
        ends[i] = (a, b)
        graph.add_edge(a, b, weight=line.length)
    for rule in rules:
        main = names.isin(rule.names).to_numpy(dtype=bool)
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
            colour[selected] = (
                interchange_colours(roads, main, selected, rule, seed)
                if rule.ramp_colours
                else rule.colour or ""
            )
        power[main] = rule.power
        colour[main] = rule.colour or ""
        print(
            f"{rule.names[0]}: {main.sum()} road segments and {len(selected)} ramp segments",
            flush=True,
        )
    return power, colour, ramp
