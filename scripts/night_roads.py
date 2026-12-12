"""Sub-metre road details for the night renderer."""

import numpy as np
import shapely

from night_lanes import TAPER_METRES


def road_detail(metres):
    """Fade local optics away as a vehicle becomes a few pixels long."""
    t = np.clip((1.6 - metres) / 1.05, 0, 1)
    return float(t * t * (3 - 2 * t))


def lane_marks(roads):
    """Continuous opposing-traffic dividers and dashes between parallel lanes."""
    if roads.empty:
        return
    major = roads[
        roads.highway.isin(["motorway", "trunk", "primary", "secondary", "tertiary"])
        & ((roads.lane_count >= 2) | roads.get("divided", False))
        & (roads.length > 5)
    ].drop_duplicates("geometry")
    for road in major.itertuples():
        line = road.geometry
        if getattr(road, "divided", False):
            inner_side = 1 if road.left_driving != (road.forward_lanes > 0) else -1
            yield shapely.offset_curve(line, inner_side * road.lane_count * road.lane_width / 2)
        for lane in range(1, road.lane_count):
            offset = (road.lane_count / 2 - lane) * road.lane_width
            stripe = shapely.offset_curve(line, offset) if offset else line
            boundary = road.forward_lanes if road.left_driving else road.backward_lanes
            shared = road.lane_count - road.forward_lanes - road.backward_lanes
            if not road.one_way and boundary <= lane <= boundary + shared:
                yield stripe
            elif stripe.length > 8:
                start = 2 + (TAPER_METRES if getattr(road, "taper_start", 0) else 0)
                stop = 4 + (TAPER_METRES if getattr(road, "taper_end", 0) else 0)
                distances = np.arange(start, stripe.length - stop, 10)
                if not len(distances):
                    continue
                a = shapely.get_coordinates(shapely.line_interpolate_point(stripe, distances))
                b = shapely.get_coordinates(shapely.line_interpolate_point(stripe, distances + 3))
                yield from shapely.linestrings(np.stack([a, b], axis=1))


def vehicle_patch(centre, direction, bounds, shape, metres, reach=17):
    """Return an image window and local vehicle axes in ground metres."""
    px = (centre[0] - bounds[0]) / metres - 0.5
    py = (bounds[3] - centre[1]) / metres - 0.5
    dx, dy = direction
    end_x, end_y = px + reach * dx / metres, py - reach * dy / metres
    pad = 6 / metres + 1
    x1, x2 = max(0, int(min(px, end_x) - pad)), min(shape[1], int(max(px, end_x) + pad) + 1)
    y1, y2 = max(0, int(min(py, end_y) - pad)), min(shape[0], int(max(py, end_y) + pad) + 1)
    if x1 >= x2 or y1 >= y2:
        return None
    x = (np.arange(x1, x2, dtype=np.float32) - px) * metres
    y = (py - np.arange(y1, y2, dtype=np.float32)[:, None]) * metres
    return np.s_[y1:y2, x1:x2], dx * x + dy * y, dy * x - dx * y


def draw_vehicles(light, traffic, reflectance, bounds, metres, size, paint):
    """Paired lamps, forward spill and a small break in the road light for the car."""
    front, beam, rear = traffic
    detail = road_detail(metres)
    # Pixel integration and lens softness merge the pairs at low resolution.
    sigma = np.hypot(0.15, metres * 0.63)
    centres = (front.xy + rear.xy) / 2
    # Stable size and roof differences, independent of the headlamp era.
    lengths = 1.8 + size * 0.6
    widths = 0.82 + 0.17 * size
    # Draw reflected beams first, so the vehicle ahead always occludes
    # them regardless of the ordering of ways in the input.
    for centre, heading, white, length, width in zip(
        centres, beam.axis, front.rgb, lengths, widths
    ):
        patch = vehicle_patch(centre, heading, bounds, light.shape, metres)
        if patch is None:
            continue
        window, u, v = patch
        d = np.maximum(u - length, 0)
        spread = 0.3 + 0.125 * d
        spill = (
            np.exp(-0.5 * ((np.abs(v) - (width - 0.22)) / spread) ** 2)
            * np.minimum(1, d / 1.5)
            * np.exp(-d / (4.8 + 3 * white[0]))
            * np.clip((20 - d) / 6, 0, 1)
        )
        light[window] += (detail * 0.019 * spill * reflectance[window])[:, :, None] * white

    for centre, heading, white, red, length, half_width, albedo in zip(
        centres, beam.axis, front.rgb, rear.rgb, lengths, widths, paint
    ):
        patch = vehicle_patch(centre, heading, bounds, light.shape, metres, reach=0)
        if patch is None:
            continue
        window, u, v = patch
        tile = light[window]
        # Rounded body, darker glass, and a roof reflecting local light.
        edge = np.hypot(
            np.maximum(np.abs(u) - length + 0.28, 0), np.maximum(np.abs(v) - half_width + 0.36, 0)
        )
        body = np.clip(0.5 + (0.36 - edge) / np.clip(metres, 0.28, 0.72), 0, 1)
        roof = np.exp(-(((u + 0.18) / (length * 0.45)) ** 4))
        tile *= (1 - detail * body * (0.95 - (0.10 + 0.48 * albedo) * roof))[:, :, None]
        lateral = np.abs(v) - (half_width - 0.22)
        head = 0
        tail = (
            0.005
            * np.exp(-(((u + length + 0.45) / 1.3) ** 2) - (v / 1.15) ** 2)
            * reflectance[window]
        )
        # Split a fixed amount of flux over two lamps. A much fainter halo
        # preserves their tint around the hot centres.
        for sign in (-1, 1):
            r2 = (u - sign * length) ** 2 + lateral**2
            glow = 0.008 / sigma**2 * np.exp(-0.5 * r2 / sigma**2) + 0.006 * np.exp(
                -0.5 * r2 / 0.83**2
            )
            if sign > 0:
                head += glow
            else:
                tail += glow
        tile += detail * (head[:, :, None] * white + tail[:, :, None] * red)
