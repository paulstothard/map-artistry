"""Optional atmospheric and DEM passes for the existing night scene."""

import ctypes as ct
from functools import lru_cache
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter


@lru_cache(maxsize=2)
def native(component):
    """Compile only on demand. Nothing is written to the checkout or the workspace."""
    compiler = shutil.which("c++")
    if not compiler:
        raise ValueError("Night clouds and angled views need a C++17 compiler (c++).")
    with TemporaryDirectory() as folder:
        path = Path(folder) / "render.so"
        source = Path(__file__).with_name(f"night_{component}.cpp")
        subprocess.run(
            [
                compiler,
                "-O3",
                "-std=c++17",
                "-shared",
                "-fPIC",
                "-pthread",
                str(source),
                "-o",
                str(path),
            ],
            check=True,
        )
        lib = ct.CDLL(str(path))
    return lib


def ptr(array):
    if array.dtype not in (np.float32, np.int32) or not array.flags.c_contiguous:
        raise ValueError("Expected contiguous 32-bit render buffer")
    return ct.c_void_p(array.ctypes.data)


def resized(array, size):
    if array.ndim == 2:
        return np.asarray(Image.fromarray(array).resize(size, Image.Resampling.BILINEAR))
    return np.stack([resized(c, size) for c in np.moveaxis(array, 2, 0)], axis=2)


def atmosphere(image, args, span, camera=None, depth=None, terrain=None):
    """Integrate the same cloud volume along orthographic or perspective rays."""
    settings = args.lighting.clouds
    vertical = camera is None
    # Resolve the slow-varying transmission at a bounded resolution. Only the
    # air is resampled. Lamps and the underlying map retain their full detail.
    w, h = image.size
    scale = min(1, 1800 / max(w, h))
    width, height = max(1, round(w * scale)), max(1, round(h * scale))
    nx = max(2, min(768, w))
    ny = max(2, round(nx * h / w))
    if not vertical and not args.haze and not (settings.density and settings.coverage):
        return 1.0, 0.0
    if vertical:
        camera = [0, 0, 4000, 0, 1, 1, 0, 0]
        depth = np.zeros((height, width), dtype="f")
        terrain = np.zeros((ny, nx), dtype="f")
    else:
        camera = [*camera[:-1], camera[-1] * scale]
        terrain = resized(terrain, (nx, ny))
        depth = resized(depth, (width, height))
    # Light falling on snow also contributes to the cloud underside.
    rgb = np.asarray(image.resize((nx, ny), Image.Resampling.BOX), dtype="f")
    irr = np.maximum(rgb - np.array([7, 11, 17], dtype="f"), 0) ** 1.22
    fields = [terrain]
    for metres in (46, 163, 480):
        field = gaussian_filter(irr, min(nx / 12, metres * nx / span), axes=(0, 1))
        fields.append(field**0.78 * np.array([1.85, 1.60, 1.37], dtype="f"))
    grid = np.ascontiguousarray(np.dstack(fields), dtype="f")
    rng = np.random.default_rng((args.seed + 209) % (1 << 64))
    noise = rng.standard_normal((128, 128, 128), dtype="f")
    # Stay between observer and terrain at both neighbourhood and city scale.
    alt = min(camera[2] * 0.55, np.clip(span * 0.055, 480, 2160))
    size = np.clip(span * 0.039, 315, 1550)
    thick = min(0.28 * alt, 0.35 * size)
    cloud = settings.density * 0.86 if settings.coverage else 0
    cut = 1.55 - 2.6 * settings.coverage
    # The map already contains local haze. Only the angled view adds the
    # extra atmospheric path between observer and individual surfaces.
    mist = 0 if vertical else args.haze * 0.74
    params = np.array([*camera, span, mist, cloud, cut, alt, size, thick, 0.32], dtype="f")
    volume = np.empty((height, width, 4), dtype="f")
    integrate = native("clouds").integrate
    integrate.restype = None
    integrate(width, height, ptr(depth), ptr(params), nx, ny, ptr(grid), ptr(noise), ptr(volume))
    if (width, height) != image.size:
        volume = resized(volume, image.size)
    return volume[:, :, :1] ** 0.82, volume[:, :, 1:]


def photograph(scene, image, emitters, args):
    span = image.width * scene.metres
    if emitters is None:
        transmission, air = atmosphere(image, args, span)
        rgb = np.asarray(image, dtype="f") * transmission + air
    else:
        from night_perspective import project

        rgb, camera, depth, terrain = project(scene, image, emitters, args)
        transmission, air = atmosphere(image, args, span, camera, depth, terrain)
        # Optical bloom follows transmission, so obscured points cannot
        # produce bright halos in front of the clouds.
        rgb = (rgb * transmission + air).clip(0, 550)
        rad = (rgb / 255) ** 1.78
        u = max(0.75, image.width / 1850)
        bloom = 0.35 * rad + 0.52 * gaussian_filter(rad, 0.54 * u, axes=(0, 1))
        for radius, power in [(2.15, 0.14), (11, 0.07), (39, 0.038)]:
            k = max(1, int(radius * u / 3))
            small = resized(rad, (max(1, image.width // k), max(1, image.height // k)))
            bloom += power * resized(
                gaussian_filter(small, radius * u / k, axes=(0, 1)), image.size
            )
        rgb = 255 * bloom ** (1 / 1.78)
        rgb = np.minimum(rgb, 176) + 79 * (1 - np.exp(-np.maximum(rgb - 176, 0) / 79))
    return Image.fromarray(np.rint(rgb.clip(0, 255)).astype("uint8"))
