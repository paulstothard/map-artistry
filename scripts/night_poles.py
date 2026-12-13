"""Layout of shared motorway lighting, in the projected road coordinates."""

import numpy as np
import shapely


def median_arms(roads, mapped, nearest, axis):
    """Find poles centred between two parallel, opposing main carriageways.

    Keep one mapped station for colour and power. Return vectors from the pole
    to both road centres so the bulbs and their pavement footprints can differ.
    """
    eligible = ((roads.highway == "motorway") & roads.one_way & (roads.lighting != "no")).to_numpy()
    candidates = np.flatnonzero(eligible[nearest])
    if not len(candidates):
        return None
    main = np.flatnonzero(eligible)
    segments = roads.geometry.to_numpy()
    row, other = shapely.STRtree(segments[main]).query(
        mapped[candidates], predicate="dwithin", distance=28
    )
    pole = candidates[row]
    left, right = nearest[pole], main[other]
    names = roads.street.to_numpy()
    valid = (left != right) & (names[left] == names[right])
    pole, left, right = pole[valid], left[valid], right[valid]
    if not len(pole):
        return None
    points = mapped[pole]
    offsets = []
    for lines in (segments[left], segments[right]):
        targets = shapely.get_point(shapely.shortest_line(points, lines), 1)
        offsets.append(shapely.get_coordinates(targets) - shapely.get_coordinates(points))
    a, b = offsets
    near, far = np.linalg.norm(a, axis=1), np.linalg.norm(b, axis=1)
    # Similar setbacks and opposite normals exclude shoulder and bridge poles.
    lines = segments[right]
    d = shapely.line_locate_point(lines, points)
    before = shapely.line_interpolate_point(lines, np.maximum(d - 1, 0))
    after = shapely.line_interpolate_point(lines, d + 1)
    direction = shapely.get_coordinates(after) - shapely.get_coordinates(before)
    forward = roads.forward_lanes.to_numpy() > 0
    sign = np.where(forward[left] == forward[right], 1, -1)
    valid = (
        (near >= 5)
        & (far - near < 4)
        & ((a * b).sum(1) < -0.95 * near * far)
        & ((axis[pole] * direction).sum(1) * sign < -0.93 * np.linalg.norm(direction, axis=1))
    )
    if not valid.any():
        return None
    indices, first = np.unique(pole[valid], return_index=True)
    return indices, a[valid][first], b[valid][first]


def regular_distances(line, poles, fallback):
    """Fill gaps at the local pitch without moving surveyed stations."""
    nearby = poles.query(line, predicate="dwithin", distance=28)
    stations = np.sort(shapely.line_locate_point(line, poles.geometries[nearby]))
    gaps = np.diff(stations)
    typical = gaps[(gaps > 35) & (gaps < 105)]
    pitch = np.median(typical) if len(typical) >= 4 else fallback
    if not len(stations):
        count = round(line.length / pitch)
        return (np.arange(count) + 0.5) * line.length / max(count, 1)
    if line.is_closed:
        stations = np.r_[stations, stations[0] + line.length]
        ends = []
    else:
        ends = [
            np.arange(stations[0] - pitch, 0, -pitch)[::-1],
            np.arange(stations[-1] + pitch, line.length, pitch),
        ]
    fills = [
        a + np.arange(1, n) * gap / n
        for a, gap in zip(stations, np.diff(stations))
        if (n := round(gap / pitch)) >= 2
    ]
    return np.sort(np.concatenate([np.empty(0), *ends, *fills]) % line.length)
