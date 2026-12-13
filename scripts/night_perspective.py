"""Perspective projection of the lit map on a georeferenced elevation mesh."""

import numpy as np
import rasterio
from rasterio.transform import from_bounds
from rasterio.warp import reproject, Resampling
from scipy.ndimage import map_coordinates, distance_transform_edt, gaussian_filter
import shapely

from night_aerial import native, ptr, resized
from night_data import height_metres


def terrain_grid(path, crs, bounds, size):
    """North-up heights in metres, relative to the median terrain elevation."""
    if not path.is_file():
        raise ValueError(f"An angled night view needs a local DEM at {path}")
    w, h = size
    dem = np.empty((h, w), dtype="f")
    with rasterio.open(path) as src:
        reproject(
            rasterio.band(src, 1),
            dem,
            dst_crs=crs,
            dst_transform=from_bounds(*bounds, w, h),
            dst_nodata=np.nan,
            resampling=Resampling.bilinear,
        )
    bad = ~np.isfinite(dem)
    if bad.mean() > 0.01:
        raise ValueError("Local DEM does not cover this view. Reduce the span or move the centre.")
    if bad.any():
        dem = dem[tuple(distance_transform_edt(bad, return_distances=False, return_indices=True))]
    return dem - np.median(dem)


def frame(camera, w, h, span, terrain):
    """Fit the frustum to the map at both elevation extremes, before drawing."""
    bearing, tilt = np.radians([camera.heading, camera.tilt])
    s, c = np.sin(bearing), np.cos(bearing)
    si, co = np.cos(tilt), np.sin(tilt)
    f = max(w, h) * 1.04
    u = np.array([-1, 1, -1, 1]) * w / (2 * f)
    v = np.array([1, 1, -1, -1]) * h / (2 * f)
    dz = si - v * co
    fw = co + v * si
    rays = np.array([fw * s + u * c, fw * c - u * s]) / dz
    # The central ray hits the requested centre at the median elevation.
    shift = np.array([[s], [c]]) * co / si
    limit = np.array([[1], [h / w]]) * span * 0.465
    # For each corner, |altitude*(ray-shift) - elevation*ray| <= limit.
    delta = rays - shift
    high = min(
        np.min((limit + np.sign(delta) * rays * z) / np.maximum(abs(delta), 1e-9))
        for z in [terrain.min(), terrain.max()]
    )
    if high < terrain.max() + 15 or any(
        np.any(abs(delta * high - rays * z) > limit + 1e-3) for z in [terrain.min(), terrain.max()]
    ):
        raise ValueError("Terrain too steep for this framing. Reduce tilt or increase span.")
    cx, cy = -shift[:, 0] * high
    return cx, cy, high, s, c, si, co, f


def project(scene, image, emitters, args):
    width, height = image.size
    if min(width, height) < 32:
        raise ValueError("Angled views need at least 32 pixels on each side.")
    # Supersample smaller images to retain thin lamps and window mullions.
    ss = 2 if width * height <= 5400000 else 1
    w, h = width * ss, height * ss
    mpp = scene.metres
    span = width * mpp
    mid = (scene.extent[:2] + scene.extent[2:]) / 2
    bounds = scene.extent + scene.pad * mpp * np.array([1, 1, -1, -1])
    path = args.dem_path
    step = max(10, max(width, height) * mpp / 1800)
    nx, ny = [max(32, round(n * mpp / step)) for n in (width, height)]
    terrain = terrain_grid(path, scene.highway.crs, bounds, (nx, ny))
    camera = frame(args.lighting.camera, w, h, span, terrain)
    cx, cy, cz, s, c, si, co, f = camera
    print(f"DEM relief {np.ptp(terrain):.1f} m, camera {cz:.0f} m above median terrain", flush=True)

    def elev(x, y):
        return map_coordinates(
            terrain,
            [(height / 2 - y / mpp) * ny / height - 0.5, (width / 2 + x / mpp) * nx / width - 0.5],
            order=1,
            mode="nearest",
        )

    def screen(x, y, z):
        right = (x - cx) * c - (y - cy) * s
        forward = (x - cx) * s + (y - cy) * c
        depth = forward * co - (z - cz) * si
        scale = f / np.maximum(1, depth)
        return w / 2 + right * scale, h / 2 - (forward * si + (z - cz) * co) * scale, depth

    lib = native("facades")
    lib.surface.restype = lib.draw.restype = None
    out = np.zeros((h, w, 3), dtype="f")
    depth = np.full((h, w), np.inf, dtype="f")
    texture = np.array(image, dtype="f")

    def mesh(x, y, z, tex):
        pts = np.ascontiguousarray(
            np.stack(
                [*screen(x, y, z), x / mpp + (width - 1) / 2, (height - 1) / 2 - y / mpp], axis=-1
            ),
            dtype="f",
        )
        lib.surface(
            w, h, ptr(out), ptr(depth), x.shape[1], x.shape[0], ptr(pts), ptr(tex), width, height
        )

    gx, gy = np.meshgrid(
        ((np.arange(nx) + 0.5) / nx - 0.5) * span, (0.5 - (np.arange(ny) + 0.5) / ny) * height * mpp
    )
    # Shade only where the existing map has reflectance. Leave water flat.
    sy, sx = np.gradient(terrain, height * mpp / ny, span / nx)
    shade = resized(np.clip(1 + 0.85 * sy - 0.72 * sx, 0.53, 1.5), image.size).copy()
    if scene.water is not None:
        shade[scene.water[scene.pad : -scene.pad, scene.pad : -scene.pad]] = 1
    texture *= shade[:, :, None]
    # Lift long bridge decks to the interpolated approach heights. Keep their
    # lights off the exposed riverbed below them.
    decks = []
    roads = scene.roads
    if "bridge" in roads:
        for row in roads[roads.bridge.isin(["yes", "viaduct"]) & (roads.length > 65)].itertuples():
            ends = np.asarray(row.geometry.coords)[[0, -1], :2] - mid
            if np.any(abs(ends) > np.array([span, height * mpp]) / 2):
                continue
            start, end = ends
            length = np.linalg.norm(end - start)
            if length < 0.96 * row.geometry.length:
                continue
            direction = (end - start) / length
            side = np.array([-direction[1], direction[0]])
            half = row.lane_count * row.lane_width / 2 + 3.5
            z0, z1 = elev(*ends.T)
            if z0 + z1 < 2 * elev(*ends.mean(axis=0)[:, None])[0] + 6:
                continue
            # Preserve the bends in the mapped bridge instead of cutting a
            # straight chord through the lamp rows.
            offsets = np.asarray(row.geometry.coords)[:, :2] - mid - start
            along, across = offsets @ direction, offsets @ side
            if np.any(np.diff(along) <= 0):
                continue
            decks.append((start, direction, side, length, half, z0, z1, along, across))
    ground = texture.copy() if decks else texture
    for start, direction, side, length, half, z0, z1, along, across in decks:
        corners = start + np.array([0, length])[:, None] * direction
        lo, hi = corners.min(0), corners.max(0)
        x0, y0 = np.maximum(0, ((lo - half - 45) / mpp + [width / 2, height / 2]).astype(int))
        x1, y1 = np.minimum(
            [width, height], ((hi + half + 45) / mpp + [width / 2, height / 2]).astype(int)
        )
        rr, cc = np.mgrid[height - y1 : height - y0, x0:x1]
        x = (cc + 0.5 - width / 2) * mpp - start[0]
        y = (height / 2 - rr - 0.5) * mpp - start[1]
        dist = x * direction[0] + y * direction[1]
        offset = abs(x * side[0] + y * side[1] - np.interp(dist, along, across))
        fade = np.clip((half + 35 - offset) / 21, 0, 1) * np.clip(
            np.minimum(dist, length - dist) / 16, 0, 1
        )
        weight = fade[:, :, None].astype("f")
        ground[rr, cc] += weight * (np.array([6, 11, 19], dtype="f") - ground[rr, cc])
    mesh(gx, gy, terrain, ground)
    for start, direction, side, length, half, z0, z1, along, across in decks:
        dist, off = np.meshgrid(np.linspace(0, length, 65), [-half, 0, half])
        off += np.interp(dist, along, across)
        x, y = start[:, None, None] + direction[:, None, None] * dist + side[:, None, None] * off
        mesh(x, y, np.maximum(elev(x, y) + 0.3, z0 + (z1 - z0) * dist / length + 1), texture)
    if not np.isfinite(depth).all():
        raise ValueError("Incomplete DEM projection. Reduce tilt or increase span.")
    del texture, ground, gx, gy, shade
    draw_buildings(lib, scene.buildings, mid, screen, elev, out, depth, args)

    points = np.zeros((height, width, 3), dtype="f")
    for xy, above, rgb, on_road in emitters:
        if not len(xy):
            continue
        x, y = (xy - mid).T
        z = elev(x, y) + above
        for start, direction, side, length, half, z0, z1, along, across in decks:
            if not on_road:
                break
            t = (x - start[0]) * direction[0] + (y - start[1]) * direction[1]
            offset = (x - start[0]) * side[0] + (y - start[1]) * side[1]
            on = (t >= 0) & (t < length) & (abs(offset - np.interp(t, along, across)) < half + 5)
            z[on] = np.maximum(z[on], z0 + (z1 - z0) * t[on] / length + above + 1)
        px, py, d = screen(x, y, z)
        ix = np.flatnonzero((px >= 0) & (px < w) & (py >= 0) & (py < h) & (d > 1))
        ix = ix[depth[py[ix].astype(int), px[ix].astype(int)] + 0.75 >= d[ix]]
        xx, yy = px[ix] / ss - 0.5, py[ix] / ss - 0.5
        # Suppress distant subpixel lights while keeping a distinct optical core.
        power = rgb[ix]
        energy = power / np.maximum(0.005, power.max(axis=1, keepdims=True)) ** 0.30
        factor = (
            (width / 1700) ** 2
            * 260
            * args.exposure
            * np.clip((cz * 1.55 / d[ix]) ** 1.52, 0.07, 2.25)
        )
        for dx in (0, 1):
            for dy in (0, 1):
                col, row = np.floor(xx).astype(int) + dx, np.floor(yy).astype(int) + dy
                weight = (1 - abs(col - xx)) * (1 - abs(row - yy)) * factor
                np.add.at(
                    points,
                    (row.clip(0, height - 1), col.clip(0, width - 1)),
                    energy * weight[:, None],
                )
    depth = depth.reshape(height, ss, width, ss).mean((1, 3))
    out *= 0.20 + 0.8 * out / 255
    surface = resized(out, image.size)
    del out
    core = gaussian_filter(points, max(0.42, width / 3700), axes=(0, 1))
    rgb = (
        surface * 0.60
        + core / (1 + core / 610)
        + gaussian_filter(points, width / 1250, axes=(0, 1)) * 0.09
    )
    rgb = (np.sqrt(0.04 + 3.2 / 255 * rgb) - 0.2) * 255 / 1.6
    rgb *= np.clip(0.82 + rgb / 182, 0.76, 1.31) * 1.19
    return rgb, [*camera[:-1], f / ss], depth, terrain


def draw_buildings(lib, buildings, mid, screen, elev, out, depth, args):
    """Extrude the mapped footprints, testing roofs and walls against the DEM."""
    import pandas as pd

    if buildings.empty:
        return
    h, w = depth.shape

    def values(key):
        return (
            buildings[key].fillna("").to_numpy()
            if key in buildings
            else np.full(len(buildings), "")
        )

    polygons = buildings.geometry.to_numpy()
    ids = pd.util.hash_array(shapely.to_wkb(polygons)) % 16777213
    typ = values("building")
    area = shapely.area(polygons)
    xy = shapely.get_coordinates(shapely.centroid(polygons)) - mid
    x, y = xy.T
    z = elev(x, y)
    office = np.isin(typ, ["office", "commercial", "hospital", "university", "hotel"])
    ht = np.zeros(len(polygons))
    if "height" in buildings or "building:levels" in buildings:
        heights, levels = values("height"), values("building:levels")
        for i in np.flatnonzero((heights != "") | (levels != "")):
            ht[i] = height_metres(heights[i], levels[i])
    guess = np.select(
        [typ == "apartments", office, typ == "industrial", area > 1300, area > 85],
        [14, 13, 9, 9, 6],
        default=3,
    )
    ht = np.where((ht > 0) & (ht < 1000), ht, guess * (0.84 + 0.32 * (ids % 113) / 113))
    px, py, d = screen(x, y, z)
    _, top, td = screen(x, y, z + ht)
    keep = (
        (d > 5)
        & (td > 5)
        & (px > -0.1 * w)
        & (px < 1.1 * w)
        & (py > -0.1 * h)
        & (top < 1.1 * h)
        & (area > 40)
        & (py - top > 1.5)
    )
    if not keep.any():
        return
    rings = shapely.get_exterior_ring(polygons[keep])
    counts = shapely.get_num_coordinates(rings).astype("i")
    coords, ix = shapely.get_coordinates(rings, return_index=True)
    ex, ey = (coords - mid).T
    starts = np.cumsum(counts) - counts
    along = np.cumsum(np.r_[0, np.hypot(np.diff(ex), np.diff(ey))])
    along -= along[starts[ix]]
    ground = elev(ex, ey)
    heights = ht[keep]
    base = np.maximum(z[keep], np.maximum.reduceat(ground, starts) - heights * 0.45)
    amb = out[py[keep].astype(int).clip(0, h - 1), px[keep].astype(int).clip(0, w - 1)].mean(axis=1)
    snow = np.full(len(counts), args.lighting.snow.coverage)
    style = np.ascontiguousarray(np.c_[ids[keep], heights, snow, amb, office[keep]], dtype="f")
    vertices = np.empty((2 * len(ix), 5), dtype="f")
    for roof, level in enumerate((ground - 1.4, (base + heights)[ix])):
        vx, vy, vd = screen(ex, ey, level)
        vertices[np.arange(len(ix)) + starts[ix] + counts[ix] * roof] = np.column_stack(
            [vx, vy, vd, along, (level - base[ix]) / heights[ix]]
        )
    # Reject an entire footprint if any of its vertices crosses the near
    # plane. Projecting such a wall would fill a spurious screen-sized wedge.
    visible = np.minimum.reduceat(vertices[:, 2], 2 * starts) > 1
    if not visible.all():
        vertices = vertices[np.repeat(visible, 2 * counts)]
        counts, style = counts[visible], style[visible]
    lib.draw(w, h, ptr(out), ptr(depth), len(counts), ptr(counts), ptr(vertices), ptr(style))
