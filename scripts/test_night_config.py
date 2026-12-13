"""Offline tests for shared night build and gallery settings."""

import contextlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import yaml

from night_simulation import parse_args


class NightConfigTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name)
        self.configs = self.workspace / "configs"
        self.configs.mkdir()
        self.overlay = self.configs / "test-place-night-simulation-overlay.yaml"
        self.argv = ["Test, Place", "--workspace", folder.name]

    def test_overlay_and_explicit_cli(self):
        self.overlay.write_text(
            """
map:
  night_simulation:
    span_km: 14
    center: "53.5,-113.5"
    traffic: 0
    exposure: 1.5
    driving_side: left
    led_kelvin: 4750
    roads:
      - names: [Example Road]
        colour: orange
        christmas_colours: [red, green]
    christmas: {enabled: true, coverage: 0}
"""
        )
        args = parse_args(self.argv, build=True)
        self.assertEqual(args.span_km, 14)
        self.assertEqual(args.exposure, 1.5)
        self.assertEqual(args.driving_side, "left")
        self.assertEqual(args.traffic, 0)
        self.assertTrue(args.christmas)
        self.assertEqual(args.lighting.christmas.coverage, 0)
        self.assertEqual(args.lighting.roads[0].christmas_colours, ("red", "green"))
        base = yaml.safe_load((self.configs / "test-place-night-simulation-base.yaml").read_text())
        self.assertEqual(base["map"]["night_simulation"]["exposure"], 1)
        self.assertFalse(base["map"]["night_simulation"]["christmas"]["enabled"])
        args = parse_args(
            [*self.argv, "--span-km", "region", "--traffic", "1", "--driving-side", "right"],
            build=True,
        )
        final = yaml.safe_load(args.config_path.read_text())["map"]["night_simulation"]
        self.assertIsNone(final["center"])
        self.assertEqual(final["traffic"], 1)
        self.assertEqual(final["driving_side"], "right")
        self.assertEqual(final["led_kelvin"], 4750)
        self.assertEqual(final["christmas"]["power"], 1)

    def test_presets_and_isolation(self):
        preset = Path(__file__).resolve().parents[1] / "examples/night/edmonton.yaml"
        self.overlay.write_text(preset.read_text())
        args = parse_args(self.argv)
        self.assertEqual(len(args.lighting.landmarks), 2)
        self.assertEqual(args.lighting.roads[0].power, 3.2)
        self.assertFalse(args.christmas)
        self.assertFalse(parse_args(["Other", *self.argv[1:]]).lighting.roads)
        named = parse_args(["Other", *self.argv[1:], "--lighting", str(preset)])
        self.assertEqual(named.lighting, args.lighting)
        legacy = self.workspace / "flat.yaml"
        legacy.write_text("saturation: 2\nchristmas: {coverage: 0.2}")
        extra = parse_args([*self.argv, "--lighting", str(legacy), "--christmas"])
        self.assertEqual(extra.lighting.roads, args.lighting.roads)
        self.assertEqual(extra.lighting.saturation, 2)
        self.assertEqual(extra.lighting.christmas.coverage, 0.2)
        self.assertTrue(extra.christmas)

    def test_invalid_overlay_before_loading_data(self):
        for setting in (
            "exposur: 1",
            "era: invalid",
            "hour: 24",
            "background: 1",
            "realism: 1",
            "roads: [{names: [X], ramp_colours: [yellow]}]",
            "roads: [{names: [X], ramp_power: 2, ramp_colours: []}]",
            "traffic: false",
            "christmas: {enabled: 42}",
            "roads: [bad]",
        ):
            with self.subTest(setting=setting):
                self.overlay.write_text("map:\n  night_simulation:\n    " + setting)
                with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                    parse_args(self.argv, build=True)
        self.assertFalse((self.configs / "test-place-night-simulation-final.yaml").exists())
