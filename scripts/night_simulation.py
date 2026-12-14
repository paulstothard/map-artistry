#!/usr/bin/env python3
"""Simulate aerial night photography from discrete OpenStreetMap light sources."""

import argparse
from hashlib import sha256
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from PIL import Image, ImageChops, PngImagePlugin
from rasterio.features import rasterize
from rasterio.transform import from_bounds
from scipy.ndimage import gaussian_filter, zoom
from scipy.special import ndtr
from scipy.spatial import cKDTree
import shapely
import yaml

from night_poles import median_arms, regular_distances
from night_snow import reflected_sky, snow_cover
from night_lanes import assign_lanes, pavement_shapes, separate_carriageways, taper_loss
from night_roads import draw_vehicles, lane_marks, road_detail
from night_background import render_background
from night_config import configure
from night_data import height_metres, load_view
from night_lighting import landmark_footprints, road_lighting, road_targets


# Artistic priors: pole spacing (m), probability of lighting in built-up
# areas, vehicles per lane-km in the evening, and relative fixture power.
ROADS = {
    "motorway": (42, 0.85, 14, 1.65),
    "trunk": (40, 0.92, 12, 1.55),
    "primary": (35, 0.98, 11, 1.40),
    "secondary": (34, 0.97, 8, 1.25),
    "tertiary": (36, 0.90, 4.5, 0.88),
    "residential": (44, 0.76, 1.0, 0.42),
    "living_street": (40, 0.70, 0.55, 0.32),
    "unclassified": (43, 0.45, 1.5, 0.44),
    "service": (45, 0.05, 0.25, 0.28),
    "path": (32, 0, 0, 0.35),
}
LED_SHARE = {"sodium_dominant": 0.06, "mixed_retrofit": 0.52, "led_dominant": 0.96}
QUEUE_FLOW = 3.5  # Peak occupancy multiplier at a simulated red light.
# Approximate linear RGB for warm and neutral LEDs and high pressure sodium.
WARM = np.array([1.0, 0.53, 0.22])
NEUTRAL = np.array([0.76, 0.90, 1.0])
SODIUM = np.array([1.0, 0.29, 0.038])
MERCURY = np.array([0.36, 0.85, 0.68])
LIGHT_COLOURS = {
    "white": NEUTRAL,
    "cool_white": [0.36, 0.78, 1],
    "warm_white": WARM,
    "orange": SODIUM,
    "yellow": [1, 0.62, 0.07],
    "red": [1, 0.015, 0.005],
    "blue": [0.05, 0.24, 1],
    "green": [0.09, 1, 0.22],
    "purple": [0.42, 0.045, 1],
    "pink": [1, 0.06, 0.37],
}


def tags(frame, name):
    if name not in frame:
        return np.full(len(frame), "", dtype=object)
    return frame[name].fillna("").astype(str).to_numpy()


def ids(frame):
    if "id" in frame and frame.id.notna().all():
        return frame.id.to_numpy(dtype=np.uint64)
    return pd.util.hash_array(shapely.to_wkb(frame.geometry.values))


def random_values(keys, seed):
    """SplitMix64 gives each source an independent, repeatable draw per stream."""
    value = np.asarray(keys, dtype=np.uint64) + np.uint64((seed * 0x9E3779B97F4A7C15) % (1 << 64))
    value = (value ^ (value >> 30)) * np.uint64(0xBF58476D1CE4E5B9)
    value = (value ^ (value >> 27)) * np.uint64(0x94D049BB133111EB)
    return (value ^ (value >> 31)).astype(float) / 2**64


def grid_keys(xy, size):
    cells = np.floor(xy / size).astype(np.int64).view(np.uint64)
    return (cells[:, 0] << 32) + cells[:, 1]


def repeat_indices(count):
    rows = np.repeat(np.arange(len(count)), count)
    local = np.arange(len(rows)) - (np.cumsum(count) - count)[rows]
    return rows, local


@dataclass
class Sources:
    xy: np.ndarray
    rgb: np.ndarray
    axis: np.ndarray | None = None


@dataclass
class Lamps:
    xy: np.ndarray
    power: float | np.ndarray
    axis: np.ndarray
    technology: np.ndarray | None = None
    colour: np.ndarray | None = None
    legacy: bool | np.ndarray = False
    aim: np.ndarray | None = None
    christmas: tuple[np.ndarray, np.ndarray] | None = None
    arms: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None
    christmas_glow: np.ndarray | None = None


@dataclass
class BuildingLights:
    xy: np.ndarray
    intensity: np.ndarray
    commercial: np.ndarray
    axis: np.ndarray
    christmas: Sources | None = None
    facility: np.ndarray | None = None


def district_field(xy, size, seed):
    """Interpolate random values in world space to avoid square retrofit zones."""
    position = xy / size
    corner = np.floor(position)
    fx, fy = (position - corner).T
    result = np.zeros(len(xy))
    for dx, wx in ((0, 1 - fx), (1, fx)):
        for dy, wy in ((0, 1 - fy), (1, fy)):
            keys = grid_keys(corner + [dx, dy], 1)
            result += wx * wy * (random_values(keys, seed) - 0.5)
    return result


def fixtures(group, args):
    xy, technology = group.xy, group.technology
    amount = args.variation
    # Neighbouring fixtures tend to be replaced together. Small fixture-to-
    # fixture variations survive within each district.
    keys = grid_keys(xy, 1)
    district = district_field(xy, args.lighting.district_metres, args.seed + 1)
    street = district_field(xy, 120, args.seed + 14)
    led = ndtr((district + 0.63 * street) / 0.23) < LED_SHARE[args.era]
    # A few isolated replacements break up otherwise coordinated retrofits.
    led ^= random_values(keys, args.seed + 20) < 0.035 * amount
    if technology is not None and args.era == "mixed_retrofit":
        led[np.isin(technology, ["led", "LED"])] = True
        led[
            np.isin(
                technology,
                [
                    "sodium",
                    "sodium_vapor",
                    "sodium_vapour",
                    "high_pressure_sodium",
                    "low_pressure_sodium",
                ],
            )
        ] = False
    # Camera white balance is fixed. Interpolate warm 2700 K to cool 5000 K.
    kelvin = args.led_kelvin + amount * (
        1550 * district_field(xy, 320, args.seed + 2)
        + 480 * (random_values(keys, args.seed + 3) - 0.5)
    )
    white = np.clip((kelvin - 2700) / 2300, 0, 1)
    color = WARM + white[:, None] * (NEUTRAL - WARM)
    amber = 0.18 + amount * (0.38 * street + 0.22 * (random_values(keys, args.seed + 21) - 0.5))
    color[~led] = SODIUM + (WARM - SODIUM) * amber[~led, None]
    if args.lighting.realism:
        # Keep cool retrofits and sodium runs distinct through highlight compression.
        color[led] = WARM + white[led, None] ** 1.6 * (LIGHT_COLOURS["cool_white"] - WARM)
        color[~led] = [1, 0.39, 0.032] + amber[~led, None] * [0, 0.2, 0.08]
    # A few neighbourhoods retain groups of old mercury-vapour fixtures.
    # Only unclassified lamps on local streets and lots are candidates.
    if np.any(group.legacy):
        mercury = group.legacy & ~led & (district_field(xy, 260, args.seed + 44) > 0.32)
        if technology is not None:
            mercury &= np.isin(technology, ["", "unknown"])
        color[mercury] = MERCURY
    if args.era == "mixed_retrofit":
        if technology is not None:
            color[np.isin(technology, ["mercury", "mercury_vapor", "mercury_vapour"])] = MERCURY
            color[technology == "metal_halide"] = NEUTRAL
        if group.colour is not None:
            for name, rgb in LIGHT_COLOURS.items():
                color[group.colour == name] = rgb
    if group.christmas is not None:
        indices, rgb = group.christmas
        color[indices] = rgb
    district_power = district_field(xy, 420, args.seed + 22)
    fixture_power = random_values(keys, args.seed + 4) - 0.5
    intensity = group.power * np.exp(amount * (1.25 * district_power + 1.35 * fixture_power - 0.12))
    if args.lighting.realism:
        # Nearby lamps share some screening and dimming along a block.
        block = district_field(xy, 105, args.seed + 75)
        intensity *= np.exp(amount * (1.6 * block - 0.19))
        intensity *= np.where(group.legacy, 0.55, 1.0)
    # Very dim, partially obstructed lights occur even on mapped streets.
    intensity[random_values(keys, args.seed + 23) < amount * 0.065] *= 0.14
    if group.christmas is not None and args.lighting.realism:
        ix = group.christmas[0]
        power = np.broadcast_to(group.power, intensity.shape)
        intensity[ix] = power[ix] * (
            1 + amount * (0.12 * district_power[ix] + 0.08 * fixture_power[ix])
        )
    return Sources(xy, intensity[:, None] * color, group.axis)


def street_sources(group, args):
    """Split a median pole after choosing its colour. Conserve total energy."""
    source = fixtures(group, args)
    if group.arms is None:
        return source, group.aim
    ix, a, b = group.arms
    xy = source.xy.copy()
    aim = np.zeros_like(xy) if group.aim is None else group.aim.copy()
    # The luminaire overhangs the median. The peak of its beam reaches
    # farther, towards the lane centres on its own side of the divider.
    xy[ix] += a * 0.27
    aim[ix] = a * 0.60
    source.rgb[ix] *= 0.5
    return Sources(
        np.vstack([xy, source.xy[ix] + b * 0.27]),
        np.vstack([source.rgb, source.rgb[ix]]),
        np.vstack([source.axis, source.axis[ix]]),
    ), np.vstack([aim, b * 0.60])


def prepare_roads(highways, driving_side="right"):
    roads = highways[highways.geom_type == "LineString"].copy()
    kind = np.array([k.removesuffix("_link") for k in tags(roads, "highway")], dtype=object)
    lit = tags(roads, "lit")
    kind[np.isin(kind, ["pedestrian", "cycleway", "footway"])] = "path"
    roads["kind"] = kind
    roads["lighting"] = lit
    visible = np.isin(kind, list(ROADS)) & (roads.length.to_numpy() > 0)
    visible &= np.isin(tags(roads, "tunnel"), ["", "no"])
    visible &= ~np.isin(tags(roads, "covered"), ["yes", "arcade"])
    visible &= (kind != "path") | np.isin(lit, ["yes", "24/7", "automatic"])
    roads = roads[visible].copy()
    roads["street"] = tags(roads, "name")
    assign_lanes(roads, driving_side)
    return roads


def lamp_types(lamps):
    method = tags(lamps, "lamp_type")
    return np.where(np.isin(method, ["", "electric"]), tags(lamps, "light:method"), method)


def local_development(roads, centres, land):
    """Distinguish streets in a settlement from roads passing isolated buildings."""
    middle = shapely.line_interpolate_point(roads.geometry.values, 0.5, normalized=True)
    # A few nearby buildings also work in places without land-use polygons.
    distances, _ = centres.query(shapely.get_coordinates(middle), k=[4])
    developed = distances[:, 0] < 150
    zones = shapely.STRtree(land.geometry.values)
    developed[zones.query(middle, predicate="dwithin", distance=60)[0]] = True
    return developed


def street_string(lines, points, rule):
    """Return each pole’s colour and halo gain along the merged road geometry."""
    palette = np.array([LIGHT_COLOURS[c] for c in rule.christmas_colours])
    chain = shapely.STRtree(lines).nearest(points)
    if not rule.christmas_spacing:
        along = shapely.line_locate_point(lines[chain], points)
        order = np.lexsort((along, chain))
        _, rank = repeat_indices(np.bincount(chain))
        rgb = np.empty((len(points), 3))
        rgb[order] = palette[rank % len(palette)]
        return rgb, np.full(len(points), rule.christmas_glow)

    # Synchronize both sides of a divided ring road using a single distance
    # reference. Each closed loop should contain a whole number of repeats.
    length = shapely.length(lines)
    closed = shapely.is_closed(lines)
    longest = length.argmax()
    # A crop can cut both loops into open arcs at different distances.
    # Use the same station on the longer arc where they run alongside.
    near = shapely.dwithin(lines, lines[longest], 85)[chain]
    paired = np.flatnonzero(near & (chain != longest))
    if len(paired):
        a, b = lines[chain[paired]], np.repeat(lines[longest], len(paired))
        heading_a = tangents(a, shapely.line_locate_point(a, points[paired]))
        heading_b = tangents(b, shapely.line_locate_point(b, points[paired]))
        same = shapely.dwithin(b, points[paired], 85) & (abs((heading_a * heading_b).sum(1)) > 0.94)
        chain[paired[same]] = longest
    count = length / rule.christmas_spacing
    count[closed] = np.maximum(1, np.rint(count[closed] / len(palette))) * len(palette)
    position = shapely.line_locate_point(lines[chain], points, normalized=True) * count[chain]
    # Emphasise the centre of a colour run only in its diffuse halo.
    # The bulbs themselves keep their actual positions and intensity.
    glow = rule.christmas_glow * (0.015 + 0.985 * np.sin(np.pi * position) ** 8)
    return palette[position.astype(int) % len(palette)], glow


def decorate_streets(roads, rules, sources, memberships):
    """Order mapped and inferred lamps together after removing missing and duplicate poles."""
    indices = [np.flatnonzero(ids >= 0) for ids in memberships]
    membership = np.concatenate([ids[ix] for ids, ix in zip(memberships, indices)])
    if not len(membership):
        return
    xy = np.concatenate([group.xy[ix] for group, ix in zip(sources, indices)])
    rgb = np.empty((len(xy), 3))
    glow = np.zeros(len(xy))
    for i in np.unique(membership):
        parts = roads.geometry[roads.string_id == i].drop_duplicates().to_numpy()
        lines = shapely.get_parts(shapely.line_merge(shapely.multilinestrings(parts)))
        selected = membership == i
        rgb[selected], glow[selected] = street_string(lines, shapely.points(xy[selected]), rules[i])
    start = 0
    for group, ix in zip(sources, indices):
        if len(ix):
            group.christmas = ix, rgb[start : start + len(ix)]
            gains = glow[start : start + len(ix)]
            if gains.any():
                group.christmas_glow = np.zeros(len(group.xy))
                group.christmas_glow[ix] = gains
        start += len(ix)


def street_lights(highways, roads, args, detail=0, centres=None):
    if detail:
        roads = roads.drop_duplicates("geometry")
    lamps = highways[
        (tags(highways, "highway") == "street_lamp")
        & (highways.geom_type == "Point")
        & (tags(highways, "lit") != "no")
    ]
    method = lamp_types(lamps)
    colours = tags(lamps, "light:colour").copy()
    rules = args.lighting.roads
    festive = args.christmas and any(rule.christmas_colours for rule in rules)
    if args.lighting.roads:
        if "boost" not in roads:
            roads = roads.copy()
            roads["boost"], roads["tint"], roads["ramp"] = road_lighting(
                roads, args.lighting.roads, args.seed
            )
        # Repeated ways in overlapping extracts must not receive two bright rows.
        targeted = (roads.boost != 1) | (roads.tint != "") | roads.ramp
        if festive:
            names, _ = road_targets(roads)
            ids = {
                name: i if rule.christmas_colours else -1
                for i, rule in enumerate(rules)
                for name in rule.names
            }
            roads = roads.copy()
            roads["string_id"] = names.map(ids).fillna(-1).astype(int)
            targeted |= roads.string_id >= 0
            memberships = [np.full(len(lamps), -1)]
        roads = roads[~(targeted & roads.geometry.duplicated())]
    mapped = lamps.geometry.to_numpy()
    axis = np.zeros((len(mapped), 2))
    mapped_power = np.ones(len(mapped))
    aim = None
    legacy = np.zeros(len(mapped), dtype=bool)
    local = ["residential", "living_street", "tertiary"]
    if len(roads) and len(mapped):
        lines = roads.geometry.to_numpy()
        index = shapely.STRtree(lines).nearest(mapped)
        nearest = lines[index]
        axis = tangents(nearest, shapely.line_locate_point(nearest, mapped))
        # Limit the adjustment to nearby verges. A lamp in a park or plaza
        # need not share the power of the nearest driveway.
        nearby = shapely.distance(nearest, mapped) <= 10
        if detail:
            # A verge lamp throws most of its light toward the carriageway.
            # Keep the bright bulb itself at the mapped pole.
            target = shapely.get_point(shapely.shortest_line(mapped, nearest), 1)
            shift = shapely.get_coordinates(target) - shapely.get_coordinates(mapped)
            weight = np.clip((20 - shapely.distance(nearest, mapped)) / 8, 0, 1)
            aim = shift * (0.7 * detail * weight[:, None])
        legacy = nearby & np.isin(roads.kind.to_numpy()[index], local)
        road_power = np.array([ROADS[k][3] for k in roads.kind.to_numpy()[index[nearby]]])
        mapped_power[nearby] = np.minimum(1.0, 0.25 + 0.75 * road_power)
        if args.lighting.realism:
            # Retain the road-class hierarchy even where individual poles are mapped.
            mapped_power[nearby] = road_power
        if args.lighting.roads:
            # Mapped lamps keep their documented technology and colour.
            distance = shapely.distance(nearest, mapped)
            assigned = distance <= 15
            if festive:
                # Median poles can serve both carriageways. Include those close
                # enough to suppress an inferred motorway lamp on the verge.
                string_id = roads.string_id.to_numpy()[index]
                motorway = roads.kind.to_numpy()[index] == "motorway"
                assigned |= (string_id >= 0) & motorway & (distance <= ROADS["motorway"][0] * 0.68)
                memberships[0][assigned] = string_id[assigned]
            mapped_power[assigned] *= roads.boost.to_numpy()[index[assigned]]
            unknown = assigned & np.isin(method, ["", "unknown"]) & (colours == "")
            colours[unknown] = roads.tint.to_numpy()[index[unknown]]
    sources = [
        Lamps(
            shapely.get_coordinates(mapped),
            mapped_power,
            axis,
            method,
            colours,
            legacy,
            aim,
        )
    ]
    if args.lighting.realism and len(roads) and len(mapped):
        sources[0].arms = median_arms(roads, mapped, index, axis)
    poles = shapely.STRtree(mapped)
    # Check development before merging so an urban section cannot light a
    # whole rural continuation of the same named road.
    plausible = roads.developed | ~roads.lighting.isin(["", "unknown"])
    group_keys = ["street", "lighting"]
    if args.lighting.roads:
        plausible |= roads.ramp
        group_keys += ["boost", "tint", "ramp"]
        if festive:
            group_keys.append("string_id")
    # Merge adjoining ways before sampling. Traffic stays on the original,
    # directed geometry, since line_merge may reverse individual parts.
    for kind, (spacing, probability, _, power) in ROADS.items():
        spacing *= args.spacing
        selected = roads[(roads.kind == kind) & (roads.lighting != "no") & plausible]
        if selected.empty:
            continue
        groups = selected.groupby(group_keys, sort=False)
        chains = []
        boosts, tints, strings, inferred = [], [], [], []
        for key, group in groups:
            lit = key[1]
            boost, tint, ramp = key[2:5] if args.lighting.roads else (1, "", False)
            parts = group.geometry.to_numpy()
            if len(parts) > 1:
                parts = shapely.get_parts(shapely.line_merge(shapely.multilinestrings(parts)))
            if lit in ("", "unknown") and not ramp:
                keys = pd.util.hash_array(shapely.to_wkb(parts))
                parts = parts[random_values(keys, args.seed + 5) < probability]
            chains.extend(parts)
            if args.lighting.realism and centres is not None:
                inferred.extend(
                    [lit in ("", "unknown") and not ramp and boost == 1 and not tint] * len(parts)
                )
            if args.lighting.roads:
                boosts.extend([boost] * len(parts))
                tints.extend([tint] * len(parts))
                if festive:
                    strings.extend([key[-1]] * len(parts))
        lines = np.asarray(chains, dtype=object)
        length = shapely.length(lines)
        keys = pd.util.hash_array(shapely.to_wkb(lines))
        phase = random_values(keys, args.seed + 6)
        count = np.maximum(0, np.ceil(length / spacing - phase).astype(int))
        # Fill motorway strings at regular intervals across adjacent way splits.
        regular = np.zeros(len(lines), dtype=bool)
        if kind == "motorway" and festive:
            regular = np.array(
                [i >= 0 and rules[i].christmas_spacing > 0 for i in strings], dtype=bool
            )
        intervals = {}
        for i in np.flatnonzero(regular):
            intervals[i] = regular_distances(lines[i], poles, spacing)
            count[i] = len(intervals[i])
        rows, index = repeat_indices(count)
        distance = spacing * (index + phase[rows])
        for i, values in intervals.items():
            distance[rows == i] = values
        pole_key = keys[rows] ^ (index.astype(np.uint64) << 32)
        jitter = (random_values(pole_key, args.seed + 24) - 0.5) * 0.23 * spacing * args.variation
        jitter[regular[rows]] = 0
        distance = np.clip(distance + jitter, 0, length[rows])
        points = shapely.line_interpolate_point(lines[rows], distance)
        # Some runs use a single verge, others alternate sides.
        xy = shapely.get_coordinates(points)
        direction = tangents(lines[rows], distance)
        layout = random_values(keys[rows], args.seed + 25)
        side = np.where(
            layout < 0.48 * args.variation,
            np.where(layout < 0.24 * args.variation, -1, 1),
            1 - 2 * (index % 2),
        )
        verge = 2 if kind == "path" else 4
        if detail and kind != "path" and len(points):
            # Keep inferred poles just outside the traffic lanes.
            nearest = shapely.STRtree(selected.geometry.values).nearest(points)
            width = (selected.lane_count * selected.lane_width).to_numpy()[nearest] / 2 + 0.75
            verge = (4 + detail * (width - 4))[:, None]
            if "divided" in selected and selected.divided.any():
                divided = selected.divided.to_numpy()[nearest]
                # Place poles outside the taper, clear of the opposing carriageway.
                rows_on_road = selected.geometry.to_numpy()[nearest]
                along = shapely.line_locate_point(rows_on_road, points)
                original = tangents(rows_on_road, along)
                sign = np.sign(np.sum(direction * original, axis=1))
                right = selected.left_driving.to_numpy()[nearest] != (
                    selected.forward_lanes.to_numpy()[nearest] > 0
                )
                side = np.where(divided, sign * np.where(right, 1, -1), side)
                verge[:, 0] -= taper_loss(
                    selected.taper_start.to_numpy()[nearest],
                    selected.taper_end.to_numpy()[nearest],
                    along,
                    shapely.length(rows_on_road),
                )
        if regular.any():
            fixed = regular[rows]
            # Use a consistent shoulder rather than alternating sides.
            side[fixed] = 1
        xy += direction[:, ::-1] * [1, -1] * side[:, None] * verge
        keep = random_values(pole_key, args.seed + 26) >= 0.043 * args.variation
        keep[regular[rows]] = True
        keep[poles.query(shapely.points(xy), predicate="dwithin", distance=spacing * 0.68)[0]] = (
            False
        )
        if detail and kind == "path":
            # A parallel sidewalk often shares the street's lighting.
            shared = cKDTree(np.concatenate([source.xy for source in sources]))
            keep &= shared.query(xy)[0] > 16 * detail
        colours = None
        if args.lighting.roads:
            power = power * np.asarray(boosts)[rows[keep]]
            colours = np.asarray(tints, dtype=object)[rows[keep]]
            if festive:
                memberships.append(np.asarray(strings, dtype=int)[rows[keep]])
        if any(inferred):
            # A single developed midpoint can otherwise light kilometres of
            # empty road. Only screen speculative poles, never explicit runs.
            guess = np.asarray(inferred)[rows[keep]]
            rural = isolation(xy[keep][guess], centres)
            power = np.broadcast_to(power, (keep.sum(),)).copy()
            power[guess] *= (1 - 0.97 * rural) ** 2
        aim = None
        if detail:
            aim = (shapely.get_coordinates(points[keep]) - xy[keep]) * (0.7 * detail)
        sources.append(
            Lamps(xy[keep], power, direction[keep], colour=colours, legacy=kind in local, aim=aim)
        )
    if festive:
        decorate_streets(roads, rules, sources, memberships)
    return sources


def tangents(lines, distance):
    before = shapely.line_interpolate_point(lines, np.maximum(0, distance - 1))
    after = shapely.line_interpolate_point(lines, distance + 1)
    delta = shapely.get_coordinates(after) - shapely.get_coordinates(before)
    return delta / np.maximum(0.001, np.linalg.norm(delta, axis=1, keepdims=True))


def traffic_flow(xy, direction, highways, args):
    """Vary occupancy continuously along a road, even where OSM splits it."""
    # A shared lull can span several lanes or adjoining ways. A second,
    # direction-dependent field lets oncoming traffic pass through the gap.
    shared = district_field(xy, 120, args.seed + 27)
    east = district_field(xy, 70, args.seed + 28)
    north = district_field(xy, 70, args.seed + 30)
    wave = shared + 0.48 * (direction[:, 0] * east + direction[:, 1] * north)
    # Roughly equal areas above and below the mean preserve traffic volume.
    flow = 1 + np.tanh(9 * wave)

    signals = highways[
        (tags(highways, "highway") == "traffic_signals") & (highways.geom_type == "Point")
    ]
    if len(signals) and len(xy):
        locations = shapely.get_coordinates(signals.geometry.values)
        distance, nearest = cKDTree(locations).query(xy)
        near = np.flatnonzero(distance < 40)
        delta = locations[nearest[near]] - xy[near]
        along = np.sum(delta * direction[near], axis=1)
        across = np.abs(delta[:, 0] * direction[near, 1] - delta[:, 1] * direction[near, 0])
        # Opposite approaches share a phase. A red light concentrates cars
        # upstream and leaves a clear stretch immediately downstream.
        phase = random_values(grid_keys(locations[nearest[near]], 60), args.seed + 29)
        east_west = np.abs(direction[near, 0]) > np.abs(direction[near, 1])
        stopped = (across < 11) & (east_west == (phase < 0.5))
        flow[near[stopped & (along > 0)]] = QUEUE_FLOW
        flow[near[stopped & (along <= 0)]] = 0.04
    return np.maximum(0, 1 + args.variation * (flow - 1))


def isolation(xy, centres):
    """Grade settlement density along long roads, using nearby building clusters."""
    distance, _ = centres.query(xy, k=[12], distance_upper_bound=520)
    return np.clip((distance[:, 0] - 140) / 380, 0, 1)


def vehicles(roads, highways, args, centres=None):
    # Overlapping map extracts can repeat a way, doubling its headlights.
    # Keep distinct parts of a split way even when they share an OSM ID.
    roads = roads.drop_duplicates(["id", "geometry"] if "id" in roads else ["geometry"])
    density = np.array([ROADS[k][2] for k in roads.kind], dtype=float)
    # Even without inferred lamps, urban vehicle densities can trace a bright
    # grid across farmland. Keep through traffic on major routes.
    local = roads.kind.isin(["residential", "living_street", "unclassified", "service"])
    outside = ~roads.developed & roads.lighting.isin(["", "unknown", "no"])
    density[outside & local] *= 0.15
    density[outside & roads.kind.isin(["tertiary", "secondary"])] *= 0.45
    density[np.isin(tags(roads, "access"), ["no", "private"])] = 0
    activity = np.interp(
        args.hour, [0, 3, 6, 8, 17, 20, 22, 24], [0.45, 0.12, 0.65, 1.6, 1.8, 1, 0.75, 0.45]
    )
    # One candidate per roughly eight metres of lane prevents overlapping
    # vehicles in queues. With the same seed, heavier traffic fills more of
    # the same slots rather than relocating the cars already on the road.
    length = roads.length.to_numpy()
    lanes = roads.lane_count.to_numpy(dtype=int)
    slots = np.maximum(1, (length / 8).astype(int))
    cell_length = length / slots
    occupancy = density * activity * args.traffic * cell_length / 1000
    rows, index = repeat_indices(np.where(occupancy > 0, lanes * slots, 0))
    car_keys = ids(roads)[rows] ^ (index.astype(np.uint64) << 32)
    draws = random_values(car_keys, args.seed + 7)
    # Cull impossible candidates before doing geometry work on city-scale maps.
    possible = draws < occupancy[rows] * (1 + (QUEUE_FLOW - 1) * args.variation)
    rows, index, car_keys = rows[possible], index[possible], car_keys[possible]
    lane = index % lanes[rows]
    # Forward lanes are on the physical right of the way in right-hand
    # traffic. Mirror the lane index for left-driving roads. Skip turn pockets.
    ordered = np.where(roads.left_driving.to_numpy()[rows], lanes[rows] - 1 - lane, lane)
    forward = ordered >= lanes[rows] - roads.forward_lanes.to_numpy()[rows]
    usable = forward | (ordered < roads.backward_lanes.to_numpy()[rows])
    rows, index, car_keys, lane, forward, ordered = (
        a[usable] for a in (rows, index, car_keys, lane, forward, ordered)
    )
    slot = index // lanes[rows]
    jitter = 0.26 * (random_values(car_keys, args.seed + 8) - 0.5)
    distance = cell_length[rows] * (slot + 0.5 + jitter)
    lines = roads.geometry.to_numpy()[rows]
    xy = shapely.get_coordinates(shapely.line_interpolate_point(lines, distance))
    tangent = tangents(lines, distance)
    offset = (lane - (lanes[rows] - 1) / 2) * roads.lane_width.to_numpy()[rows]
    xy += tangent[:, ::-1] * [1, -1] * offset[:, None]
    keep = np.ones(len(rows), dtype=bool)
    if "taper_start" in roads:
        loss = taper_loss(
            roads.taper_start.to_numpy()[rows],
            roads.taper_end.to_numpy()[rows],
            distance,
            length[rows],
            clearance=3,
        )
        outer = np.where(forward, lanes[rows] - 1 - ordered, ordered)
        keep &= (loss == 0) | (loss <= outer * roads.lane_width.to_numpy()[rows])

    direction = tangent * np.where(forward, 1, -1)[:, None]
    if args.variation or args.lighting.realism:
        flow = traffic_flow(xy, direction, highways, args) if len(rows) else np.empty(0)
        if args.lighting.realism:
            rural = (
                isolation(xy, centres)
                if centres is not None
                else outside.to_numpy()[rows].astype(float)
            )
            rural[~roads.lighting.isin(["", "no", "unknown"]).to_numpy()[rows]] *= 0.25
            through = (
                roads.kind.map({"motorway": 0.55, "trunk": 0.35}).fillna(0.19).to_numpy()[rows]
            )
            # Long quiet intervals separate passing groups of rural vehicles.
            pulses = 1 + 0.95 * args.variation * np.tanh(
                10 * district_field(xy, 550, args.seed + 80)
            )
            flow *= 1 - rural * (1 - np.clip(through * pulses, 0, 1))
        keep &= draws[possible][usable] < occupancy[rows] * flow
    xy, direction, car_keys = xy[keep], direction[keep], car_keys[keep]
    intensity = (0.45 + random_values(car_keys, args.seed + 10))[:, None]
    if args.lighting.realism:
        intensity *= 0.62 - 0.32 * rural[keep, None]
    white = random_values(car_keys, args.seed + 32) < LED_SHARE[args.era]
    headlights = intensity * np.where(white[:, None], [0.48, 0.51, 0.55], [0.58, 0.39, 0.20])
    return [
        Sources(xy + direction * 2, headlights),
        Sources(xy + direction * 7, headlights * 0.52, direction),
        Sources(xy - direction * 2, intensity * [0.33, 0.012, 0.003]),
    ]


def building_lights(buildings, roads, land, pois, args, metres, centres=None):
    shapes = buildings.geometry.to_numpy()
    keys = ids(buildings)
    kinds = tags(buildings, "building")
    area = shapely.area(shapes)
    commercial = np.isin(
        kinds,
        [
            "commercial",
            "retail",
            "industrial",
            "warehouse",
            "hospital",
            "office",
            "hotel",
            "apartments",
            "university",
        ],
    )
    zones = land[np.isin(tags(land, "landuse"), ["industrial", "commercial", "retail"])]
    inside = shapely.STRtree(zones.geometry.values).query(
        shapely.centroid(shapes), predicate="within"
    )[0]
    commercial[inside] = True
    commercial |= area > 550
    evening = np.interp(args.hour, [0, 3, 6, 18, 21, 24], [0.34, 0.12, 0.36, 0.78, 0.75, 0.34])
    neighbourhood = district_field(
        shapely.get_coordinates(shapely.centroid(shapes)), 260, args.seed + 33
    )
    occupancy = np.where(commercial, 0.43 + evening * 0.56, evening)
    occupancy = np.clip(occupancy + args.variation * 0.62 * neighbourhood, 0.02, 0.98)
    active = random_values(keys, args.seed + 11) < occupancy
    outbuildings = np.isin(
        kinds, ["garage", "garages", "shed", "roof", "carport", "construction", "ruins"]
    )
    active &= ~outbuildings
    active |= tags(buildings, "lit") == "yes"
    active &= (area > 48) & (tags(buildings, "lit") != "no")
    entrances = pois[(pois.geom_type == "Point") & ~np.isin(tags(pois, "entrance"), ["", "no"])]
    attached, door = shapely.STRtree(entrances.geometry.values).query(
        shapes, predicate="dwithin", distance=1
    )
    has_door = np.zeros(len(shapes), dtype=bool)
    has_door[attached] = True
    print(
        f"{has_door.sum():,} buildings with mapped entrances, {np.count_nonzero(active & ~has_door):,} with inferred lights",
        flush=True,
    )
    lit_doors = active[attached]
    doors = entrances.geometry.to_numpy()[door[lit_doors]]
    # Pick a frontage near a road or loading aisle. Spread a limited cluster
    # of lights along that edge, leaving large roofs mostly unlit.
    chosen = np.flatnonzero(active & ~has_door)
    outlines = shapely.get_exterior_ring(shapes[chosen])
    street = roads[roads.kind != "path"].geometry.to_numpy()
    perimeter = shapely.length(outlines)
    if len(street):
        nearest = shapely.STRtree(street).nearest(shapely.centroid(shapes[chosen]))
        near = shapely.shortest_line(outlines, street[nearest])
        origin = shapely.line_locate_point(outlines, shapely.get_point(near, 0))
    else:
        origin = perimeter * random_values(keys[chosen], args.seed + 12)
    count = np.where(commercial[chosen], np.clip(np.ceil(perimeter / 75), 1, 6), 1).astype(int)
    rows, index = repeat_indices(count)
    offsets = (index - (count[rows] - 1) / 2) * 14
    offsets += (
        (random_values(keys[chosen[rows]] ^ index.astype(np.uint64), args.seed + 34) - 0.5)
        * args.variation
        * 8
    )
    distance = (origin[rows] + offsets) % perimeter[rows]
    points = shapely.line_interpolate_point(outlines[rows], distance)
    xy = shapely.get_coordinates(np.concatenate([points, doors]))
    owner = np.concatenate([chosen[rows], attached[lit_doors]])
    bright = commercial[owner]
    light_keys = grid_keys(xy, 1)
    # Separate colour and power. Each property shares an occupancy and
    # brightness profile, with smaller variations between individual doors.
    level = random_values(keys[owner], args.seed + 35) - 0.5
    local = random_values(light_keys, args.seed + 13) - 0.5
    intensity = np.where(bright, 1.1, 0.19) * np.exp(
        args.variation * (neighbourhood[owner] + 2.3 * level + 0.85 * local - 0.22)
    )
    if args.lighting.realism and centres is not None:
        rural = isolation(xy, centres)
        # A few isolated properties have bright yard lights. Use actual
        # footprints so fields without buildings stay dark.
        yard = random_values(keys[owner], args.seed + 81) < 0.12
        intensity *= 1 + rural * np.where(yard, 3.0, -0.76)
        intensity *= np.exp(args.variation * district_field(xy, 310, args.seed + 82) * 2)
    ring = shapely.get_exterior_ring(shapes[owner])
    along = shapely.line_locate_point(ring, shapely.points(xy))
    windows = BuildingLights(xy, intensity, bright, tangents(ring, along))
    if args.lighting.realism:
        # Infer a shared loading or shop frontage only where the building
        # type or surrounding land use supports it. Keep the roof dark.
        facility = np.isin(kinds, ["retail", "commercial", "industrial", "warehouse"])
        facility[inside] = True
        windows.facility = facility[owner] & (area[owner] >= 800)
        size = np.clip(np.sqrt(area[owner]) / 70, 0.45, 1.6)
        intensity *= np.where(windows.facility, 1 + size * 1.4, np.where(bright, 1, 0.70))
    if args.christmas and len(owner):
        # A shop with several entrances still gets only one display.
        properties, first = np.unique(owner, return_index=True)
        eligible = ~outbuildings[properties] & ~np.isin(
            kinds[properties], ["industrial", "warehouse"]
        )
        for _, landmark in landmark_footprints(buildings, args.lighting.landmarks, report=False):
            eligible &= ~shapely.equals(shapes[properties], landmark)
        selected = first[eligible]
        windows.christmas = christmas_lights(
            ring[selected], along[selected], keys[owner[selected]], args, metres
        )
    return windows


def christmas_lights(rings, anchors, keys, args, metres):
    """Drape a short string along the exterior near each selected entrance."""
    settings = args.lighting.christmas
    keep = random_values(keys, args.seed + 51) < settings.coverage
    if not settings.power or not keep.any():
        return None
    keys, rings, anchors = keys[keep], rings[keep], anchors[keep]
    palette = np.array([LIGHT_COLOURS[c] for c in settings.colours])
    # Neighbouring homes sometimes coordinate their displays.
    xy = shapely.get_coordinates(shapely.line_interpolate_point(rings, anchors))
    scale = np.clip(args.lighting.district_metres / 3, 160, 520)
    scores = [district_field(xy, scale, args.seed + 60 + i) for i in range(len(palette))]
    coordinated = random_values(keys, args.seed + 52) < 0.65
    individual = (random_values(keys, args.seed + 53) * len(palette)).astype(int)
    primary = np.where(coordinated, np.argmax(scores, axis=0), individual)
    secondary = (random_values(keys, args.seed + 54) * len(palette)).astype(int)
    striped = random_values(keys, args.seed + 55) < 0.30

    perimeter = shapely.length(rings)
    length = np.minimum(0.28 * perimeter, 32) * (0.7 + 0.6 * random_values(keys, args.seed + 56))
    # Merge unresolved bulbs, keeping the total power of each string fixed.
    count = np.ceil(length / max(1.85, metres)).astype(int)
    count += striped & (count > 1) & (count % 2 == 1)
    rows, index = repeat_indices(count)
    distance = anchors[rows] + ((index + 0.5) / count[rows] - 0.5) * length[rows]
    points = shapely.line_interpolate_point(rings[rows], distance % perimeter[rows])
    colour = palette[np.where(striped[rows] & (index % 2 == 1), secondary[rows], primary[rows])]
    merged = striped[rows] & (count[rows] == 1)
    colour[merged] = (colour[merged] + palette[secondary[rows[merged]]]) / 2
    power = settings.power * length * 0.043 * (0.6 + 0.8 * random_values(keys, args.seed + 57))
    print(f"{len(keys):,} Christmas displays", flush=True)
    return Sources(shapely.get_coordinates(points), colour * (power / count)[rows, None])


def illuminate_buildings(sources, args):
    xy = sources.xy
    bright = sources.commercial
    white = random_values(grid_keys(xy, 1), args.seed + 36) < LED_SHARE[args.era]
    mix = np.where(bright, np.where(white, 0.82, 0.29), np.where(white, 0.25, 0.04))
    mix += args.variation * 0.32 * (random_values(grid_keys(xy, 1), args.seed + 37) - 0.5)
    color = WARM + (NEUTRAL - WARM) * np.clip(mix, 0, 1)[:, None]
    if args.lighting.realism:
        district = district_field(xy, 370, args.seed + 83)
        mix = np.clip(mix - 0.12 + 1.65 * args.variation * district, 0, 1)
        color = [1, 0.46, 0.08] + mix[:, None] * [-0.73, 0.34, 0.92]
        if sources.facility is not None:
            # Large sites often share floodlighting even in a sodium district.
            cool = sources.facility & (district < 0.15 * LED_SHARE[args.era])
            color[cool] = 0.38 * color[cool] + 0.62 * NEUTRAL
    return Sources(xy, sources.intensity[:, None] * color, sources.axis)


def lot_frame(lot):
    """Return a local grid aligned to the long side of the car park."""
    # GEOS can flag a zero slope for parallel edges even when the result
    # is valid. Check the returned geometry before using it as a basis.
    with np.errstate(invalid="ignore", divide="ignore"):
        rectangle = shapely.minimum_rotated_rectangle(lot)
    if rectangle.is_empty or not rectangle.is_valid or rectangle.area <= 0:
        rectangle = lot.envelope
    corners = shapely.get_coordinates(rectangle)
    edges = np.diff(corners, axis=0)
    lengths = np.linalg.norm(edges, axis=1)
    along = edges[lengths.argmax()] / lengths.max()
    axes = np.array([along, [-along[1], along[0]]])
    return corners[0], axes, (corners - corners[0]) @ axes.T


def parking_lights(pois, highways, args):
    lots = pois[
        (pois.geom_type == "Polygon")
        & (tags(pois, "amenity") == "parking")
        & np.isin(tags(pois, "parking"), ["", "surface"])
        & (tags(pois, "lit") != "no")
    ]
    mapped = highways[tags(highways, "highway") == "street_lamp"]
    points, axes, powers = [], [], []
    for lot, lit in zip(lots.geometry, tags(lots, "lit")):
        if lot.area < 300:
            continue
        if args.lighting.realism:
            origin, axes_xy, corners = lot_frame(lot)
            west, south = corners.min(axis=0)
            east, north = corners.max(axis=0)
        else:
            west, south, east, north = lot.bounds
        grid = np.mgrid[west + 16 : east : 38, south + 16 : north : 38].reshape(2, -1).T
        if args.lighting.realism:
            grid = origin + grid @ axes_xy
        keys = grid_keys(grid, 1)
        shift = np.column_stack(
            [random_values(keys, args.seed + 38), random_values(keys, args.seed + 39)]
        )
        grid += args.variation * 9 * (shift - 0.5)
        grid = grid[shapely.contains_xy(lot, *grid.T)]
        if not len(grid):
            grid = shapely.get_coordinates(lot.representative_point())
        if args.lighting.realism:
            # A lot has one operating schedule and rows of similarly aimed lights.
            # Small untagged sites are quieter after closing.
            size = np.clip(np.sqrt(lot.area) / 85, 0, 1)
            activity = (
                1
                if lit == "yes"
                else np.interp(args.hour, [0, 3, 7, 21, 24], [0.44, 0.25, 1, 1, 0.44])
            )
            powers.extend([(0.55 + 2.4 * size) * activity] * len(grid))
            axes.extend([axes_xy[0]] * len(grid))
        points.extend(grid)
    xy = np.asarray(points).reshape(-1, 2)
    keep = np.ones(len(xy), dtype=bool)
    keep[
        shapely.STRtree(mapped.geometry.values).query(
            shapely.points(xy), predicate="dwithin", distance=24
        )[0]
    ] = False
    xy = xy[keep]
    if args.lighting.realism:
        return Lamps(xy, np.asarray(powers)[keep], np.asarray(axes).reshape(-1, 2)[keep])
    angle = random_values(grid_keys(xy, 90), args.seed + 40) * np.pi
    return Lamps(xy, 1.3, np.column_stack([np.cos(angle), np.sin(angle)]), legacy=True)


def edge_points(line, spacing, offset=0):
    """Place fixtures in metres along an outline or on both sides of a centreline."""
    count = max(1, round(line.length / spacing))
    distances = (np.arange(count) + 0.5) * (line.length / count)
    xy = shapely.get_coordinates(shapely.line_interpolate_point(line, distances))
    if not offset:
        return xy
    side = tangents(line, distances)[:, ::-1] * [offset, -offset]
    return np.vstack([xy + side, xy - side])


def landmark_lights(buildings, args):
    """Place lights along the outer walls, optionally selecting one side."""
    for rule, shape in landmark_footprints(buildings, args.lighting.landmarks):
        ring = shape.exterior
        xy = edge_points(ring, rule.spacing)
        distances = shapely.line_locate_point(ring, shapely.points(xy))
        axis = tangents(ring, distances)
        normal = axis[:, ::-1] * [1, -1]
        if not ring.is_ccw:
            normal *= -1
        if rule.facing is not None:
            bearing = np.deg2rad(rule.facing)
            selected = normal @ [np.sin(bearing), np.cos(bearing)] >= 0.5
            xy, axis, normal = xy[selected], axis[selected], normal[selected]
        # Geographic coordinates keep a site's palette choice stable across
        # projections, crop sizes, resolutions and the order of preset entries.
        lat, lon = rule.at
        key = (round((lon + 180) * 1e6) << 32) | round((lat + 90) * 1e6)
        draw = random_values([key], args.seed + 46)[0]
        colour = rule.colours[int(draw * len(rule.colours))]
        intensity = rule.power * (
            1 + args.variation * 1.1 * (random_values(grid_keys(xy, 1), args.seed + 47) - 0.5)
        )
        print(f"{rule.label}: {len(xy)} {colour} facade lights", flush=True)
        if rule.spread and len(xy):
            # Sample a wall wash in ground metres. A broad wash can reach
            # across sloping glass. Clip the spill to the selected footprint.
            # Golden-angle samples on a half disk avoid noisy close-ups.
            t = np.arange(256) + 0.5
            radius = rule.spread * np.sqrt(-2 * np.log1p(-t / len(t)))
            phase = random_values(grid_keys(xy, 1), args.seed + 48)
            theta = np.pi * ((t * 0.61803398875 + phase[:, None]) % 1)
            along = (radius * np.cos(theta))[:, :, None]
            inward = (radius * np.sin(theta))[:, :, None]
            samples = xy[:, None] + axis[:, None] * along - normal[:, None] * inward
            keep = shapely.contains_xy(shape, samples[:, :, 0], samples[:, :, 1])
            intensity = np.repeat(intensity / keep.shape[1], keep.sum(axis=1))
            xy = samples[keep]
        yield Sources(xy, intensity[:, None] * LIGHT_COLOURS[colour])


def accent_lights(layers, buildings, roads, args):
    """Infer small sets of discrete sources from mapped features, never from city identity."""
    fixed, decorative = [], []
    evening = 17 <= args.hour < 24
    special = layers.get("special", gpd.GeoDataFrame(geometry=[], crs=buildings.crs))
    special = special[tags(special, "lit") != "no"].drop_duplicates("geometry")

    def add(group, xy, colour, power):
        group.append(Sources(xy, np.broadcast_to(np.asarray(colour) * power, (len(xy), 3))))

    # One subdued hue per installation. Adjacent parts usually share a hue.
    palette = np.array([[0.035, 0.25, 1], [0.39, 0.055, 1], [0.04, 0.64, 0.80], [1, 0.045, 0.25]])

    def hue(geometry):
        point = shapely.get_coordinates(geometry.centroid)
        draw = random_values(grid_keys(point, 400), args.seed + 45)[0]
        return palette[int(draw * len(palette))]

    # A high roof or mast is a plausible position for a small red beacon.
    towers = special[np.isin(tags(special, "man_made"), ["tower", "mast", "chimney"])]
    beacons = []
    for frame, minimum in ((buildings, 120), (towers, 90)):
        has_height = np.zeros(len(frame), dtype=bool)
        for key in ("height", "building:levels"):
            if key in frame:
                has_height |= frame[key].notna().to_numpy()
        candidates = frame[has_height]
        heights = np.array(
            [
                height_metres(h, n)
                for h, n in zip(tags(candidates, "height"), tags(candidates, "building:levels"))
            ]
        )
        high = candidates[(heights >= minimum) & (tags(candidates, "lit") != "no")]
        beacons.append(shapely.get_coordinates(high.geometry.representative_point().values))
    add(fixed, np.unique(np.vstack(beacons), axis=0), [1, 0.003, 0.001], 1.6)

    # Require actual mapped pavement. Skip unlit and unpaved strips.
    air = special[np.isin(tags(special, "aeroway"), ["runway", "taxiway"])]
    for _, row in air.iterrows():
        line = row.geometry
        if line.geom_type != "LineString" or row.get("surface") in (
            "grass",
            "dirt",
            "gravel",
            "sand",
            "water",
        ):
            continue
        if row.get("lit") != "yes" and row.get("surface") not in ("asphalt", "concrete", "paved"):
            continue
        runway = row.aeroway == "runway"
        width = height_metres(row.get("width")) or (45 if runway else 20)
        points = edge_points(line, 60 if runway else 40, min(width, 90) / 2)
        add(fixed, points, NEUTRAL if runway else [0.015, 0.10, 1], 0.55 if runway else 0.22)

    if evening:
        decorative.extend(landmark_lights(buildings, args))
        # Long, explicitly lit urban crossings over mapped water. Avoid
        # ordinary overpasses, motorway interchanges and parallel paths.
        bridges = roads[
            np.isin(tags(roads, "bridge"), ["yes", "viaduct"])
            & roads.lighting.isin(["yes", "24/7", "automatic"])
            & roads.kind.isin(["primary", "secondary", "tertiary", "trunk"])
            & (roads.length >= 350)
        ].drop_duplicates("geometry")
        water = shapely.STRtree(layers["water"].geometry.values)
        for _, bridge in bridges.iterrows():
            line = bridge.geometry
            nearby = water.geometries[water.query(line, predicate="intersects")]
            if len(nearby) and line.intersection(shapely.union_all(nearby)).length >= 70:
                half_width = height_metres(bridge.get("width")) / 2 or 1.7 * bridge.lane_count + 3
                add(decorative, edge_points(line, 18, min(half_width, 25)), hue(line), 0.46)

        # Use only the rim of a stadium or explicitly floodlit sports pitch.
        stadiums = buildings[
            (tags(buildings, "building") == "stadium") | (tags(buildings, "leisure") == "stadium")
        ]
        sports = special[
            (tags(special, "leisure") == "stadium")
            | ((tags(special, "leisure") == "pitch") & (tags(special, "lit") == "yes"))
        ]
        seen = set()
        for frame in (stadiums, sports):
            for _, row in frame.iterrows():
                shape = row.geometry
                if (
                    row.get("lit") == "no"
                    or shape.geom_type != "Polygon"
                    or shape.area < 1500
                    or shape in seen
                ):
                    continue
                seen.add(shape)
                stadium = row.get("building") == "stadium" or row.get("leisure") == "stadium"
                add(fixed, edge_points(shape.exterior, 70), NEUTRAL, 3.2 if stadium else 1.7)
                if stadium and shape.area >= 20000:
                    add(decorative, edge_points(shape.exterior, 14), hue(shape), 1.15)

        # A sign at a mapped entertainment venue, never a wash over the block.
        pois = layers["pois"]
        venues = pois[
            np.isin(tags(pois, "amenity"), ["cinema", "theatre", "nightclub", "casino"])
            & (tags(pois, "lit") != "no")
        ].drop_duplicates("geometry")
        if len(venues) and len(buildings):
            # A park or an outdoor stage can also be tagged as a theatre.
            # Require a building at the venue and a nearby street frontage.
            streets = shapely.STRtree(
                roads[~roads.kind.isin(["path", "motorway", "trunk"])].geometry.values
            )
            footprints = shapely.STRtree(buildings.geometry.values)
            frontages = set()
            for point in venues.geometry.representative_point():
                index = footprints.nearest(point)
                shape = footprints.geometries[index]
                if (
                    point.distance(shape) > 3
                    or shape.area < 100
                    or buildings.iloc[index].get("lit") == "no"
                ):
                    continue
                nearest = streets.nearest(shape)
                if nearest is None or shape in frontages:
                    continue
                street = streets.geometries[nearest]
                if shape.distance(street) < 35:
                    sign = shapely.get_point(shapely.shortest_line(shape.exterior, street), 0)
                    add(decorative, shapely.get_coordinates(sign), hue(shape), 0.9)
                    frontages.add(shape)

    def combine(groups):
        return (
            Sources(np.vstack([s.xy for s in groups]), np.vstack([s.rgb for s in groups]))
            if groups
            else Sources(np.empty((0, 2)), np.empty((0, 3)))
        )

    return combine(fixed), combine(decorative)


def deposit(sources, bounds, shape, metres):
    """Bilinear deposition preserves the energy of subpixel light sources."""
    xy = np.concatenate([s.xy for s in sources])
    rgb = np.concatenate([s.rgb for s in sources])
    x, y = (xy - [bounds[0], bounds[3]]).T / np.array([[metres], [-metres]]) - 0.5
    image = np.zeros((*shape, 3), dtype=np.float32)
    left, top = np.floor(x).astype(int), np.floor(y).astype(int)
    for col in (left, left + 1):
        for row in (top, top + 1):
            valid = (col >= 0) & (col < shape[1]) & (row >= 0) & (row < shape[0])
            weight = (1 - abs(col - x)) * (1 - abs(row - y))
            np.add.at(image, (row[valid], col[valid]), rgb[valid] * weight[valid, None])
    return image / (metres * metres)


def blur(image, sigma):
    return gaussian_filter(image, sigma, axes=(0, 1), mode="constant")


def christmas_bloom(groups, sources, extent, shape, metres, width):
    """Scatter only the decorated fixtures, before moving their beams to the road."""
    strings = []
    for group, source in zip(groups, sources):
        gain = group.christmas_glow
        if gain is None:
            continue
        if group.arms is not None:
            # street_sources appends the second arm with half the pole's energy.
            gain = np.concatenate([gain, gain[group.arms[0]]])
        ix = np.flatnonzero(gain)
        strings.append(Sources(source.xy[ix], source.rgb[ix] * gain[ix, None]))
    if not strings:
        return None
    # A fixed fraction of the frame keeps the halo visible at thumbnail size.
    # Reduce the energy close up, where bulbs can be resolved individually.
    radius = min(75, width * metres / 515)
    strength = 0.85 * min(1, (radius / 55) ** 2)
    return blur(deposit(strings, extent, shape, metres), max(0.6, radius / metres)) * strength


def ground_image(groups, cores, extent, shape, metres, radius, args):
    """Integrate an asymmetric beam along the road or building frontage."""
    if metres >= radius * 1.6 or args.variation == 0:
        return cores
    beams = []
    for source in groups:
        if source.axis is None:
            beams.append(source)
            continue
        keys = grid_keys(source.xy, 1)
        reach = radius * args.variation * (0.65 + random_values(keys, args.seed + 41))
        offset = source.axis * reach[:, None]
        # Offset the peak slightly off-axis. Weights sum to one at all scales.
        bias = (random_values(keys, args.seed + 42) - 0.5)[:, None]
        origin = source.xy + offset[:, ::-1] * [1, -1] * bias * 0.6
        for step, weight in ((-1, 0.2), (0, 0.49), (1, 0.31)):
            beams.append(Sources(origin + offset * step, source.rgb * weight))
    return deposit(beams, extent, shape, metres)


def sky_glow(lamps, extent, metres, span, args):
    """Accumulate district glow on a reduced grid before camera exposure."""
    stride = max(1, round(22 / metres))
    small = lamps
    if stride > 1:
        small = np.add.reduceat(lamps, np.arange(0, lamps.shape[0], stride), axis=0)
        small = np.add.reduceat(small, np.arange(0, lamps.shape[1], stride), axis=1) / stride**2
    step = metres * stride
    local = blur(small, 75 / step)
    glow = local * 0.18 + blur(small, 360 / step) * 0.11
    # As the view widens, neighbouring light pools merge into luminous
    # corridors. Use ground span so changing print DPI keeps the same glow.
    wide = np.clip(np.log2(span / 5000) / 3, 0, 1)
    if wide > 0:
        # Weight by local light density so isolated cars on rural roads
        # contribute very little to the broad halo.
        density = local.max(axis=2, keepdims=True)
        bright = local * (density / (density + 0.0003))
        glow += wide * (0.48 * bright + 0.55 * blur(bright, max(200, span * 0.009) / step))
    if args.background or args.lighting.realism:
        # Broad city haze needs some nearby emission. This avoids tracing
        # dark piers or empty blocks at the edge of a bright neighbourhood.
        nearby = blur(small.max(axis=2), 34 / step)
        glow *= (nearby / (nearby + 0.00030))[:, :, None]
    rows, cols = np.indices(glow.shape[:2])
    xy = np.column_stack(
        [extent[0] + (cols.ravel() + 0.5) * step, extent[3] - (rows.ravel() + 0.5) * step]
    )
    haze = district_field(xy, 840, args.seed + 43).reshape(glow.shape[:2])
    glow *= args.haze * (1 + args.variation * haze[:, :, None])
    if stride == 1:
        return glow
    scale = (lamps.shape[0] / len(glow), lamps.shape[1] / glow.shape[1], 1)
    return zoom(glow, scale, order=1)


@dataclass
class Scene:
    roads: gpd.GeoDataFrame
    highway: gpd.GeoDataFrame
    street: list[Lamps]
    windows: BuildingLights
    lots: Lamps
    accents: tuple[Sources, Sources]
    reflectance: np.ndarray
    metres: float
    extent: np.ndarray
    pad: int
    centres: cKDTree | None = None
    water: np.ndarray | None = None
    snow: np.ndarray | None = None
    buildings: gpd.GeoDataFrame | None = None


def prepare_scene(layers, bounds, args):
    roads = prepare_roads(layers["highway"], args.driving_side)
    buildings = layers["building"]
    buildings = buildings[(buildings.geom_type == "Polygon") & (buildings.area > 0)]
    land = layers["landuse"]
    land = land[
        np.isin(tags(land, "landuse"), ["retail", "residential", "industrial", "commercial"])
    ]
    accents = accent_lights(layers, buildings, roads, args)
    if not (len(roads) or len(buildings) or len(layers["highway"]) or len(accents[0].xy)):
        raise ValueError("No detailed roads, lights or buildings in this view")
    lamps = layers["highway"][tags(layers["highway"], "highway") == "street_lamp"]
    types = pd.Series(lamp_types(lamps), dtype=str).replace({"": "unknown"}).value_counts()
    print(
        f"OSM: {len(roads):,} road/path segments, {len(buildings):,} buildings, "
        f"{np.count_nonzero(tags(layers['pois'],'entrance')):,} entrances, "
        f"{np.sum(tags(layers['pois'],'amenity')=='parking'):,} parking features. "
        f"Lamp tags: {types.to_dict()}",
        flush=True,
    )
    centres = cKDTree(shapely.get_coordinates(shapely.centroid(buildings.geometry.values)))
    roads["developed"] = local_development(roads, centres, land)
    if not args.lighting.realism or not centres.n:
        centres = None
    width, height = round(args.width * args.dpi), round(args.height * args.dpi)
    metres = (bounds[2] - bounds[0]) / width
    detail = road_detail(metres)
    if detail:
        roads = roads.drop_duplicates(["geometry", "street"]).copy()
        if args.lighting.roads:
            # Match ramp junctions on the original connected network.
            roads["boost"], roads["tint"], roads["ramp"] = road_lighting(
                roads, args.lighting.roads, args.seed
            )
        roads.geometry = separate_carriageways(roads)
    street = street_lights(layers["highway"], roads, args, detail, centres)
    if args.lighting.realism and "natural" in layers:
        natural = layers["natural"]
        woods = natural[(natural.geom_type == "Polygon") & (tags(natural, "natural") == "wood")]
        if len(woods):
            trees = shapely.STRtree(woods.geometry.values)
            for group in street:
                shaded = trees.query(shapely.points(group.xy), predicate="dwithin", distance=9)[0]
                group.power = np.broadcast_to(group.power, (len(group.xy),)).copy()
                group.power[shaded] *= 0.38
    windows = building_lights(buildings, roads, land, layers["pois"], args, metres, centres)
    print(
        f"{len(accents[0].xy)} beacon, airfield and sports lights, {len(accents[1].xy)} decorative light samples",
        flush=True,
    )
    lots = parking_lights(layers["pois"], layers["highway"], args)
    print(
        f"{len(street[0].xy):,} mapped and {sum(len(s.xy) for s in street[1:]):,} inferred lamps, "
        f"{len(windows.xy):,} building and {len(lots.xy):,} parking lights",
        flush=True,
    )
    pad = min(320, int(250 / metres) + 8)
    shape = (height + pad * 2, width + pad * 2)
    extent = np.array(bounds) + pad * metres * np.array([-1, -1, 1, 1])
    transform = from_bounds(*extent, shape[1], shape[0])
    reflectance = np.full(shape, 0.43, dtype=np.float32)

    def surface(geometries, value):
        if len(geometries):
            rasterize(geometries, out=reflectance, transform=transform, default_value=value)

    water = layers["water"]
    water_reflectance = np.float32(0.035)
    surface(water[water.geom_type == "Polygon"].geometry.values, water_reflectance)
    water_mask = None
    winter = args.lighting.snow
    mask_water = (
        args.background or args.lighting.realism or winter.coverage or args.lighting.camera.tilt
    )
    if mask_water and "ocean" in layers:
        surface(layers["ocean"].geometry.values, water_reflectance)
    road_width = roads.lane_count.to_numpy() * 1.7 + 1
    if detail:
        # A parallel footpath should not widen the motor carriageway.
        path = (roads.kind == "path").to_numpy()
        surface(
            shapely.buffer(
                roads.geometry.values[path],
                (1 - detail) * road_width[path] + 1.15 * detail,
                quad_segs=2,
            ),
            1.35 - 0.79 * detail,
        )
        close_width = (roads.lane_count * roads.lane_width).to_numpy() / 2 + 0.45
        road_width = ((1 - detail) * road_width + detail * close_width)[~path]
        pavement = roads[~path]
    else:
        pavement = roads
    surface(
        pavement_shapes(pavement, road_width),
        1.35 - 0.34 * detail,
    )
    if args.lighting.realism or winter.coverage or args.lighting.camera.tilt:
        # A narrow deck can miss every pixel centre across part of a river.
        # Rasterize its centreline too, without widening other roads.
        bridge = np.isin(tags(pavement, "bridge"), ["yes", "viaduct"])
        narrow = 2 * road_width < np.sqrt(2) * metres
        surface(pavement.geometry.values[bridge & narrow], 1.35 - 0.34 * detail)
    if metres < 0.65:
        # Paint is reflective, so the markings only appear under lights.
        paint = list(lane_marks(roads))
        strength = min(1, (0.65 - metres) / 0.3)
        surface(shapely.buffer(paint, 0.13, quad_segs=2), 1.01 + 3.8 * strength)
        surface(paint, 1.01 + 3.8 * min(1, 0.21 / metres) * strength)
    surface(buildings.geometry.values, 0.085)
    if mask_water:
        # Take the mask after pavement and footprints so lights on bridges
        # and piers survive. Capture it before filtering the reflectance.
        water_mask = reflectance == water_reflectance
    snow = None
    if winter.coverage:
        snow = snow_cover(layers, reflectance, water_mask, transform, metres, winter, args.seed)
        reflectance += snow * np.float32(1.03 / 255)
    reflectance = gaussian_filter(reflectance, max(0.65, 0.22 / metres))
    grain = np.random.default_rng(args.seed % (1 << 64)).standard_normal(shape, dtype=np.float32)
    reflectance *= np.clip(1 + grain * (0.15 - 0.065 * detail), 0.35, 1.65)
    return Scene(
        roads,
        layers["highway"],
        street,
        windows,
        lots,
        accents,
        reflectance,
        metres,
        extent,
        pad,
        centres,
        water_mask,
        snow,
        buildings if args.lighting.camera.tilt else None,
    )


def render(scene, args, emitters=None):
    shape = scene.reflectance.shape
    metres, extent, pad = scene.metres, scene.extent, scene.pad
    traffic = vehicles(scene.roads, scene.highway, args, scene.centres)
    print(f"{args.era}, {args.hour:02d}h: {len(traffic[0].xy):,} vehicles", flush=True)
    street, aims = zip(*(street_sources(group, args) for group in scene.street + [scene.lots]))
    fixed, decorative = scene.accents
    detail = road_detail(metres)
    distant = traffic
    if detail:
        distant = (
            [Sources(t.xy, t.rgb * (1 - detail), t.axis) for t in traffic] if detail < 1 else []
        )
    other = distant + [illuminate_buildings(scene.windows, args), fixed]
    if scene.windows.christmas is not None:
        other.append(scene.windows.christmas)
    if args.era != "sodium_dominant":
        other.append(decorative)
    if emitters is not None:
        # Retain the actual light positions before shifting their ground footprints.
        for sources, height, on_road in (
            (street, 12, True),
            (traffic, 1, True),
            (other[len(distant) :], 4.5, False),
        ):
            emitters.extend((s.xy, height, s.rgb, on_road) for s in sources)
    halo = christmas_bloom(scene.street, street, extent, shape, metres, shape[1] - 2 * pad)
    lamps = deposit(street, extent, shape, metres)
    for source, aim in zip(street, aims):
        if aim is not None:
            source.xy = source.xy + aim
    ground = ground_image(street, lamps, extent, shape, metres, 9, args)
    pools = blur(ground, max(0.5, (9 - 2 * args.variation - 2.0 * detail) / metres)) * (
        0.75 - 0.18 * detail
    )
    del ground
    nearby = deposit(other, extent, shape, metres)
    ground = ground_image(other, nearby, extent, shape, metres, 4, args)
    pools += blur(ground, max(0.5, (4 - 0.65 * args.variation) / metres)) * 0.73
    pools *= scene.reflectance[:, :, None]
    lamps += nearby
    del ground, nearby
    light = pools
    if halo is not None:
        light += halo
        del halo
    if emitters is None:
        # A tilted camera projects these cores separately at the source height.
        light += blur(lamps, max(0.62, (0.68 - 0.44 * detail) / metres)) * 0.19
        light += blur(lamps, 2.3) * 0.065
    if args.haze:
        span = (shape[1] - 2 * pad) * metres
        glow = sky_glow(lamps, extent, metres, span, args)
        if args.lighting.realism:
            # Sample patchy atmospheric transmission in map coordinates.
            h, w = (max(2, min(240, round(n * metres / 110))) for n in shape)
            x = np.linspace(extent[0], extent[2], w)
            y = np.linspace(extent[3], extent[1], h)
            xy = np.column_stack([np.tile(x, h), np.repeat(y, w)])
            mist = district_field(xy, 1250, args.seed + 84) + 0.55 * district_field(
                xy, 340, args.seed + 85
            )
            veil = np.clip((0.13 + args.variation * mist * 0.5) * args.haze, 0, 0.55)
            veil = zoom(
                veil.reshape(h, w).astype(np.float32), (shape[0] / h, shape[1] / w), order=1
            )
            # Redistribute some of the attenuated light locally. Dense mist
            # softens adjoining lights together while clear blocks stay sharp.
            if not detail:
                for channel in np.moveaxis(light, -1, 0):
                    scattered = gaussian_filter(channel, min(5, 22 / metres))
                    channel += veil * (0.78 * scattered - channel)
            else:
                light *= 1 - veil[:, :, None]
            glow *= (0.25 + veil[:, :, None]) * np.array([0.75, 0.88, 1.0], dtype=np.float32)
            if scene.water is not None and scene.water.any():
                # Reduce diffuse haze on the land side of a bank. Direct lamps
                # stay bright, and the final water mask still excludes all haze.
                wet = gaussian_filter(scene.water, min(12, 40 / metres), output=np.float32)
                glow *= np.maximum(0, 1 - 2 * wet[:, :, None]) ** 2
        light += glow
        del glow
    if detail:
        # A faint reflection of the surrounding sky keeps an unlit lane
        # visible under a passing car without giving the road its own glow.
        light += (0.000055 * detail * scene.reflectance)[:, :, None]
        keys = grid_keys(traffic[0].xy, 1)
        draw_vehicles(
            light,
            traffic,
            scene.reflectance,
            extent,
            metres,
            random_values(keys, args.seed + 49),
            random_values(keys, args.seed + 50),
        )
    # Oblique views resolve the luminous fixtures above the pavement.
    # Reserve exposure for those cores, leaving only the dimmer pools here.
    light = light[pad:-pad, pad:-pad] * ((86 if emitters is not None else 210) * args.exposure)
    cover = scene.snow
    if cover is not None:
        cover = cover[pad:-pad, pad:-pad]
        reflected_sky(light, cover, metres)
    if args.lighting.realism:
        # Local optical bloom depends on source radiance, never on land edges.
        highlights = light * (light / (light + 0.7))
        light += 0.10 * blur(highlights, 2.1)
        del highlights
        light = blur(light, 0.48)
    # Shoulder compresses highlights while the toe holds the deep shadows.
    light /= 1 + light
    light **= 0.56
    if args.lighting.saturation != 1:
        # Increase chroma after highlight compression. Neutrals and the
        # camera black level stay fixed, even at high colour settings.
        grey = light @ np.array([0.2126, 0.7152, 0.0722], dtype=light.dtype)
        light -= grey[:, :, None]
        light *= args.lighting.saturation
        light += grey[:, :, None]
        np.clip(light, 0, 1, out=light)
    light *= 255
    if args.lighting.realism:
        # Apply a slight lens falloff and fine luminance grain in strips.
        rows, cols = light.shape[:2]
        radius_x = np.linspace(-1, 1, cols, dtype=np.float32) ** 2
        radius_y = np.linspace(-1, 1, rows, dtype=np.float32) ** 2
        rng = np.random.default_rng((args.seed + 86) % (1 << 64))
        for start in range(0, rows, 256):
            strip = light[start : start + 256]
            radius = radius_x + radius_y[start : start + 256, None]
            strip *= 1 - 0.07 * radius[:, :, None]
            noise = rng.standard_normal(strip.shape[:2], dtype=np.float32)
            strip += (noise * (0.65 + 0.012 * strip[:, :, 1]))[:, :, None]
    if scene.water is not None:
        # Last pass after haze, lens blur and grain. Only the standard map's
        # water fill and camera black level should remain on open water.
        water = scene.water[pad:-pad, pad:-pad]
        light[water if cover is None else water & (cover == 0)] = 0
    light += [2, 4, 8]
    return Image.fromarray(np.clip(light, 0, 255).astype(np.uint8))


def location_name(region):
    return re.sub(r"[^\w.-]+", "-", region.lower()).strip("-.")


def parse_args(argv=None, *, build=False):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("region")
    parser.add_argument("--workspace", type=Path, default=Path("user"))
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--center", help="Latitude,longitude in decimal degrees")
    parser.add_argument("--span-km", help="Ground width in km or region")
    parser.add_argument("--osm-file", type=Path, help="Local .osm.pbf or .osm extract")
    parser.add_argument(
        "--lighting",
        dest="lighting_path",
        type=Path,
        help="Optional night overlay or legacy lighting preset",
    )
    parser.add_argument(
        "--background",
        action="store_true",
        default=None,
        help="Use cached map layers as a background",
    )
    parser.add_argument(
        "--background-opacity", type=float, help="Override the scheme opacity (0–1)"
    )
    parser.add_argument(
        "--christmas",
        action="store_true",
        default=None,
        help="Decorate buildings and configured roads",
    )
    parser.add_argument("--variation", type=float)
    parser.add_argument("--haze", type=float)
    parser.add_argument("--width", type=float, default=12, help="Width in inches")
    parser.add_argument("--height", type=float, default=12, help="Height in inches")
    parser.add_argument("--dpi", type=int, default=200)
    parser.add_argument("--era", choices=LED_SHARE)
    parser.add_argument("--hour", type=int, choices=range(24))
    parser.add_argument(
        "--driving-side",
        choices=["right", "left"],
        help="Traffic side when the road has no driving_side tag",
    )
    parser.add_argument("--traffic", type=float)
    parser.add_argument("--exposure", type=float)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--led-kelvin", type=int)
    parser.add_argument("--spacing", type=float, help="Inferred pole spacing multiplier")
    args = parser.parse_args(argv)
    location = location_name(args.region)
    if not location:
        parser.error("Enter a region name")
    args.location = location
    try:
        config = configure(args, LIGHT_COLOURS, build=build)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    if args.era not in tuple(LED_SHARE) or args.driving_side not in ("left", "right"):
        parser.error("Unknown lighting era or driving side")
    if type(args.hour) is not int or args.hour not in range(24):
        parser.error("Hour must be an integer from 0 to 23")
    if type(args.seed) is not int or type(args.led_kelvin) is not int:
        parser.error("Seed and LED temperature must be integers")
    for key in ("variation", "haze", "traffic", "exposure", "spacing", "background_opacity"):
        if type(getattr(args, key)) not in (int, float):
            parser.error(f"{key} must be a number")
    if args.center is not None and not isinstance(args.center, str):
        parser.error("Use a latitude,longitude string for center")
    if args.span_km == "region" and args.center:
        parser.error("Use a numeric span with a custom center")
    if args.span_km != "region":
        if type(args.span_km) is bool:
            parser.error("Use a width in km or region")
        try:
            args.span_km = float(args.span_km)
        except (ValueError, TypeError):
            parser.error("Use a width in km or region")
        if not 0.1 <= args.span_km <= 100:
            parser.error("Use a city or neighbourhood span between 0.1 and 100 km")
    if not 0 <= args.background_opacity <= 1:
        parser.error("Background opacity must be 0–1")
    if not 0 <= args.variation <= 1.5 or not 0 <= args.haze <= 5:
        parser.error("Variation must be 0–1.5 and haze must be 0–5")
    for value in (args.width, args.height, args.dpi, args.exposure, args.spacing):
        if not np.isfinite(value) or value <= 0:
            parser.error("Dimensions, DPI, span, exposure and spacing must be positive and finite")
    if not 2700 <= args.led_kelvin <= 5000:
        parser.error("LED temperature must be between 2700 and 5000 K")
    if min(args.width, args.height) * args.dpi < 1:
        parser.error("Output must be at least one pixel on each side")
    if not np.isfinite(args.traffic) or args.traffic < 0:
        parser.error("Traffic must be finite and nonnegative")
    if build:
        config["map"]["night_simulation"]["span_km"] = args.span_km
        args.config_path.write_text(yaml.safe_dump(config, sort_keys=False))
        print(f"Night configuration: {args.config_path}", flush=True)
    return args


def add_background(lights, background, opacity):
    """Screen the lights over a standard map without dimming lamp highlights."""
    return ImageChops.screen(lights, background.point(lambda v: v * opacity))


def load_scene(args, region_bounds=None):
    """Share the same framing and optional underlay across CLI and gallery builds."""
    if args.lighting.camera.tilt and not args.dem_path.is_file():
        raise ValueError(f"An angled night view needs a local DEM at {args.dem_path}")
    aspect = round(args.width * args.dpi) / round(args.height * args.dpi)
    layers, bounds = load_view(
        args.workspace,
        args.location,
        args.region,
        args.center,
        args.span_km,
        aspect,
        args.osm_file,
        region_bounds,
        local_only=args.background or bool(args.lighting.camera.tilt),
        realism=args.lighting.realism
        or bool(args.lighting.snow.coverage or args.lighting.camera.tilt),
    )
    if region_bounds is not None and (not len(layers["building"]) or not len(layers["highway"])):
        raise ValueError(f"Missing detailed OSM roads or buildings for {args.region}")
    background = None
    if args.background and args.background_opacity:
        background, _ = render_background(args, layers["highway"].crs, bounds)
    return prepare_scene(layers, bounds, args), background


def render_view(scene, background, args):
    tilted = args.lighting.camera.tilt > 0
    emitters = [] if tilted else None
    image = render(scene, args, emitters)
    if background is not None:
        image = add_background(image, background, args.background_opacity)
        if "Imagery" in background.info:
            image.info["Imagery"] = background.info["Imagery"]
    clouds = args.lighting.clouds
    if tilted or (clouds.coverage and clouds.density):
        from night_aerial import photograph

        result = photograph(scene, image, emitters, args)
        result.info.update(image.info)
        return result
    return image


def main():
    args = parse_args(build=True)
    location = args.location
    try:
        scene, background = load_scene(args)
        image = render_view(scene, background, args)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from error
    output = (args.output_dir or args.workspace / "output") / f"{location}-night-simulation"
    output.mkdir(exist_ok=True, parents=True)
    span = "region" if args.span_km == "region" else f"{args.span_km:g}km"
    filename = (
        f"{location}-{span}-{args.era}-{args.hour:02d}h-"
        f"traffic{args.traffic:g}-exposure{args.exposure:g}-seed{args.seed}"
    )
    filename += f"-variation{args.variation:g}-haze{args.haze:g}"
    if args.led_kelvin != 4250 or args.spacing != 1:
        filename += f"-{args.led_kelvin}K-spacing{args.spacing:g}"
    if args.center:
        lat, lon = map(float, args.center.split(","))
        filename += f"-{lat},{lon}"
    if args.driving_side == "left":
        filename += "-left-driving"
    if args.lighting_path:
        filename += "-lighting-" + re.sub(r"[^\w.-]+", "-", args.lighting_path.stem)
    if args.background:
        filename += f"-background{args.background_opacity:g}"
    if args.christmas:
        filename += "-christmas"
    lighting = args.lighting
    if lighting.camera.tilt:
        filename += f"-tilt{lighting.camera.tilt:g}-az{lighting.camera.heading:g}"
    if lighting.snow.coverage:
        snow = lighting.snow
        filename += f"-snow{snow.coverage:g}-{snow.road_clearing:g}-{snow.frozen_water:g}"
    if lighting.clouds.coverage and lighting.clouds.density:
        filename += f"-clouds{lighting.clouds.coverage:g}-{lighting.clouds.density:g}"
    suffix = f"-{image.width}x{image.height}.png"
    if len((filename + suffix).encode()) > 255:
        # Long lighting preset names plus weather can exceed the filesystem limit.
        digest = sha256(filename.encode()).hexdigest()[:16]
        filename = filename.encode()[:210].decode(errors="ignore") + "-" + digest
    path = output / (filename + suffix)
    save_image(image, path, args)
    print(path)


def save_image(image, path, args):
    meta = PngImagePlugin.PngInfo()
    meta.add_text(
        "Copyright",
        "Map data © OpenStreetMap contributors, https://www.openstreetmap.org/copyright",
    )
    credit = image.info.get("Imagery")
    if credit:
        meta.add_text("Imagery", credit)
    meta.add_text(
        "Description",
        f"Simulated night lighting, {args.region}, {args.era}, {args.hour}:00 local time"
        + (", Christmas lights" if args.christmas else "")
        + (", snow" if args.lighting.snow.coverage else "")
        + (", clouds" if args.lighting.clouds.coverage and args.lighting.clouds.density else "")
        + (
            f", DEM tilt {args.lighting.camera.tilt:g} degrees" if args.lighting.camera.tilt else ""
        ),
    )
    image.save(path, pnginfo=meta, dpi=(args.dpi, args.dpi))


if __name__ == "__main__":
    main()
