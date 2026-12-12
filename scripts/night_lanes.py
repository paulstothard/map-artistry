"""Infer physical traffic lanes from OpenStreetMap way tags."""

from collections import defaultdict

import numpy as np
import pandas as pd
import shapely


TAPER_METRES = 18


def taper_loss(start, end, distance, length, clearance=0):
    """Width removed from the outer verge, allowing for vehicle overhang."""
    return start * np.clip(1 - (distance - clearance) / TAPER_METRES, 0, 1) + end * np.clip(
        1 - (length - distance - clearance) / TAPER_METRES, 0, 1
    )


def assign_lanes(roads, driving_side="right"):
    """Lanes are numbered left to right looking along the OSM way."""

    def tag(name):
        if name not in roads:
            return np.full(len(roads), "", dtype=object)
        return roads[name].fillna("").astype(str).to_numpy()

    def count(suffix):
        values = pd.to_numeric(tag("lanes" + suffix), errors="coerce")
        valid = (values >= 1) & (values <= 12) & (values == np.floor(values))
        turns = tag("turn:lanes" + suffix)
        inferred = np.fromiter((s.count("|") + 1 if s else 0 for s in turns), dtype=int)
        return np.where(valid, values, np.minimum(inferred, 12)).astype(int)

    highway = tag("highway")
    oneway = tag("oneway")
    reverse = oneway == "-1"
    implied = (highway == "motorway") | (tag("junction") == "roundabout")
    one = np.isin(oneway, ["yes", "1", "true", "-1"]) | ((oneway == "") & implied)
    total, forward, back, shared = (count(s) for s in ("", ":forward", ":backward", ":both_ways"))
    width = pd.to_numeric(
        pd.Series(tag("width"), dtype=str).str.replace(r"\s*m$", "", regex=True), errors="coerce"
    ).to_numpy()
    width = np.where((width >= 2.4) & (width <= 45), width, 0)
    # Prefer counts. A single tagged direction implies at least one opposing
    # lane on two-way roads. Use width and class only when counts are absent.
    narrow = np.isin(highway, ["service", "living_street"]) | (roads.kind == "path").to_numpy()
    fallback = np.where(
        narrow, 1, np.where(one, np.where(np.isin(highway, ["motorway", "trunk"]), 2, 1), 2)
    )
    estimate = np.maximum(np.rint(width / 3.3).astype(int), np.where(one | narrow, 1, 2))
    estimate = np.where(width > 0, estimate, fallback)
    directional = np.where(
        one, np.maximum(forward, back), np.maximum(1, forward) + np.maximum(1, back) + shared
    )
    missing = np.where(forward + back + shared > 0, directional, estimate)
    total = np.where(total > 0, total, missing).clip(1, 12)
    usable = total - np.where(shared <= total - 2, shared, 0)
    # Unknown odd centre lanes stay clear. Never pick opposing directions
    # independently per vehicle in a shared centre lane.
    f = np.where(forward > 0, forward, np.where(back > 0, usable - back, usable // 2))
    b = np.where(back > 0, back, np.where(forward > 0, usable - forward, usable // 2))
    invalid = (f < 1) | (b < 1) | (f + b > usable)
    f = np.where(invalid, usable // 2, f)
    b = np.where(invalid, usable // 2, b)
    roads["one_way"] = one
    roads["lane_count"] = total
    roads["forward_lanes"] = np.where(one, np.where(reverse, 0, total), np.where(total == 1, 1, f))
    roads["backward_lanes"] = np.where(one, np.where(reverse, total, 0), b)
    roads["lane_width"] = np.where(width > 0, np.clip(width / total, 2.7, 3.7), 3.2)
    side = tag("driving_side")
    roads["left_driving"] = np.where(
        np.isin(side, ["left", "right"]), side == "left", driving_side == "left"
    )


def separate_carriageways(roads):
    """Taper divided centre lines apart where they meet a two-way centre line.

    Only adjust opposite, nearly parallel arms of the same named road.
    Leave actual intersections, overpasses and routing topology alone.
    """
    lines = roads.geometry.to_numpy().copy()
    major = (
        roads.street.ne("").to_numpy()
        & roads.kind.isin(["primary", "secondary", "tertiary", "trunk"]).to_numpy()
    )
    one = roads.one_way.to_numpy()
    names = roads.street.to_numpy()
    # Index only two-way endpoints, then link the one-way approaches.
    nodes = {}
    for end in (0, -1):
        ids = np.flatnonzero(major & ~one)
        points = shapely.get_coordinates(shapely.get_point(lines[ids], end))
        for i, point in zip(ids, points):
            nodes[(names[i], *point)] = (i, end)
    matches = defaultdict(dict)
    for end in (0, -1):
        ids = np.flatnonzero(major & one)
        points = shapely.get_coordinates(shapely.get_point(lines[ids], end))
        for i, point in zip(ids, points):
            key = (names[i], *point)
            if key in nodes:
                matches[key][lines[i]] = (i, end)
    forward = roads.forward_lanes.to_numpy() > 0
    half = (roads.lane_count * roads.lane_width / 2).to_numpy()
    side = np.where(roads.left_driving, -1, 1)
    start = np.zeros(len(roads))
    finish = np.zeros(len(roads))
    divided = np.zeros(len(roads), dtype=bool)
    for key, arms in matches.items():
        if len(arms) != 2:
            continue
        (i, a), (j, b) = arms.values()
        if (forward[i] == (a == 0)) == (forward[j] == (b == 0)):
            continue
        origin = np.asarray(key[1:])
        axis = []
        for idx, end in arms.values():
            pt = shapely.line_interpolate_point(lines[idx], 10 if end == 0 else -10)
            delta = np.array(pt.coords[0][:2]) - origin
            axis.append(delta / max(0.01, np.linalg.norm(delta)))
        if np.dot(*axis) < 0.85:
            continue
        for (idx, end), direction in zip(arms.values(), axis):
            # Keep both innermost lanes half a lane from the common median.
            outgoing = forward[idx] == (end == 0)
            offset = direction[::-1] * [1, -1] * side[idx] * (1 if outgoing else -1)
            divided[idx] = True
            # Keep the inside through lane aligned. Drop excess lanes on the
            # outer verge before reaching the two-way road.
            middle, middle_end = nodes[key]
            # An arriving arm continues forward if the two-way segment starts here.
            counts = roads.forward_lanes if outgoing != (middle_end == 0) else roads.backward_lanes
            through = max(1, counts.iloc[middle])
            extra = max(0, roads.lane_count.iloc[idx] - through)
            if lines[idx].length > 24:
                (start if end == 0 else finish)[idx] = extra * roads.lane_width.iloc[idx]
            coords = shapely.get_coordinates(shapely.segmentize(lines[idx], 5))
            dist = np.linalg.norm(coords - origin, axis=1)
            fade = np.maximum(0, 1 - dist / min(55, lines[idx].length))
            lines[idx] = shapely.LineString(coords + (half[idx] * fade)[:, None] * offset)
    roads["taper_start"] = start
    roads["taper_end"] = finish
    roads["divided"] = divided
    return lines


def pavement_shapes(roads, widths):
    """Narrow the outside verge over the last 18 m of a lane drop."""
    lines = roads.geometry.to_numpy()
    polygons = shapely.buffer(lines, widths, quad_segs=2)
    if "taper_start" not in roads:
        return polygons
    mask = (roads.taper_start > 0) | (roads.taper_end > 0)
    for i in np.flatnonzero(mask):
        road = roads.iloc[i]
        line = lines[i]
        dist = np.linspace(0, line.length, max(12, int(line.length / 3)))
        xy = shapely.get_coordinates(shapely.line_interpolate_point(line, dist))
        delta = np.gradient(xy, axis=0)
        normal = (
            delta[:, ::-1]
            * [1, -1]
            / np.maximum(0.001, np.linalg.norm(delta, axis=1, keepdims=True))
        )
        if road.left_driving == (road.forward_lanes > 0):
            normal *= -1
        loss = taper_loss(road.taper_start, road.taper_end, dist, line.length)
        inner = xy - normal * widths[i]
        outer = xy + normal * (widths[i] - loss[:, None])
        polygons[i] = shapely.make_valid(shapely.Polygon(np.vstack([inner, outer[::-1]])))
    return polygons
