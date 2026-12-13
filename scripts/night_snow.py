"""Snow on the existing metric ground grid, before exposure and projection."""

import numpy as np
from PIL import Image
from rasterio.features import rasterize
from scipy.ndimage import gaussian_filter, zoom


def snow_cover(layers, surface, water, transform, metres, settings, seed):
    """Return effective snow reflectivity as bytes, with separate inland ice."""
    height, width = surface.shape
    # Wind-scoured and sheltered patches vary on a ground scale, not by pixel.
    rng = np.random.default_rng((seed + 252) % (1 << 64))
    snow = np.full(surface.shape, settings.coverage, dtype="f")
    for scale, amount in [(175, 0.16), (28, 0.09)]:
        grid = tuple(max(2, min(n, round(n * metres / scale))) for n in surface.shape)
        noise = rng.standard_normal(grid, dtype="f")
        snow += (
            zoom(noise, (height / grid[0], width / grid[1]), order=1) * amount * settings.coverage
        )
    np.clip(snow, 0, 1, out=snow)
    # Use the unsmoothed surface classes already drawn for lighting.
    woods = np.zeros(surface.shape, dtype="uint8")
    for key, tag in (("natural", "wood"), ("landuse", "forest")):
        frame = layers.get(key)
        if frame is not None and key in frame:
            trees = frame[(frame[key] == tag) & (frame.geom_type == "Polygon")]
            if len(trees):
                rasterize(trees.geometry.values, out=woods, transform=transform, default_value=1)
    snow[woods.astype(bool)] *= 0.26
    snow[surface >= 1] *= 1 - settings.road_clearing
    snow[surface == np.float32(0.085)] *= 0.78
    # A narrow ploughed strip should fade away as it becomes subpixel.
    snow = gaussian_filter(snow, min(2, max(0.62, 1.6 / metres)))
    # Only freeze inland water. Keep open sea, bridge decks and piers separate.
    snow[water] = 0
    if settings.frozen_water:
        inland = layers["water"]
        inland = inland[inland.geom_type == "Polygon"]
        if len(inland):
            ice = rasterize(inland.geometry.values, out_shape=surface.shape, transform=transform)
            snow[water & (ice > 0)] = settings.coverage * settings.frozen_water
    return np.rint(snow * 255).astype("uint8")


def reflected_sky(light, snow, metres):
    """Add cool ambient snow and softer, locally coloured reflected light."""
    # Blur at reduced resolution to bound the cost on close-up print builds.
    stride = max(1, round(16 / metres))
    for ch, level in enumerate((0.006, 0.012, 0.021)):
        channel = light[:, :, ch]
        h, w = channel.shape
        # A diffuse reflection should pick up the district's colour, never
        # replicate a bright bulb or a vehicle as a second source.
        field = np.minimum(channel, 1.5)
        if stride > 1:
            field = np.asarray(
                Image.fromarray(field).resize(
                    (max(1, w // stride), max(1, h // stride)), Image.Resampling.BOX
                )
            )
        field = gaussian_filter(field, max(1, 60 / (metres * stride)))
        if stride > 1:
            field = np.asarray(Image.fromarray(field).resize((w, h), Image.Resampling.BILINEAR))
        channel += (level + field * 0.17) * snow * (1 / 255)
