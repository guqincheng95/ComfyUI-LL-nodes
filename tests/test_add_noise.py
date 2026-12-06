import importlib.util
from pathlib import Path
import unittest

import torch


PATH = Path(__file__).resolve().parents[1] / "modules/photo/noise.py"
spec = importlib.util.spec_from_file_location("ll_add_noise_test", PATH)
noise = importlib.util.module_from_spec(spec)
spec.loader.exec_module(noise)


class AddNoiseTests(unittest.TestCase):
    def test_strength_steps_and_defaults(self):
        widgets = noise.AddNoise.INPUT_TYPES()["required"]
        strength = widgets["strength"][1]
        self.assertEqual((strength["min"], strength["max"], strength["step"]), (.1, 10., .1))
        self.assertEqual(round((strength["max"] - strength["min"]) / strength["step"]) + 1, 100)
        self.assertEqual(widgets["distribution"][1]["default"], "gaussian")
        self.assertTrue(widgets["monochrome"][1]["default"])
        self.assertTrue(widgets["tone_adaptive"][1]["default"])

    def test_bypass_returns_exact_input(self):
        rgb = torch.full((1, 3, 5, 3), .3125, dtype=torch.float16)
        self.assertIs(noise.AddNoise().apply(rgb, enabled=False)[0], rgb)

    def test_seed_is_reproducible_and_does_not_touch_global_rng(self):
        rgb = torch.full((2, 17, 19, 3), .5)
        before = torch.random.get_rng_state()
        output = noise.add_noise(rgb, seed=42)
        self.assertTrue(torch.equal(output, noise.add_noise(rgb, seed=42)))
        self.assertFalse(torch.equal(output, noise.add_noise(rgb, seed=43)))
        self.assertFalse(torch.equal(output[0], output[1]))
        self.assertTrue(torch.equal(before, torch.random.get_rng_state()))

    def test_mono_preserves_channel_differences_and_color_noise_does_not(self):
        rgb = torch.tensor([.02, .32, .97]).expand(1, 48, 49, 3)
        kwargs = {"strength": 10, "tone_adaptive": False, "seed": 3}
        mono = noise.add_noise(rgb, **kwargs)
        chroma = noise.add_noise(rgb, monochrome=False, **kwargs)
        self.assertTrue(torch.allclose(mono[..., 2] - mono[..., 0], rgb[..., 2] - rgb[..., 0], atol=1e-6))
        self.assertGreater((chroma[..., 2] - chroma[..., 0]).std().item(), .01)
        for output in (mono, chroma):
            self.assertTrue(((output >= 0) & (output <= 1)).all())

    def test_rgba_preserves_alpha_hidden_pixels_and_dtype(self):
        rgba = torch.full((1, 11, 17, 4), .5, dtype=torch.float16)
        rgba[:, 0, :, 3] = 0
        rgba[:, 0, :, :3] = .9
        clean = noise.add_noise(rgba, seed=8)
        self.assertEqual(clean.dtype, rgba.dtype)
        self.assertEqual(clean.device, rgba.device)
        self.assertEqual(clean.shape, rgba.shape)
        self.assertTrue(torch.equal(clean[..., 3], rgba[..., 3]))
        self.assertTrue(torch.equal(clean[:, 0], rgba[:, 0]))
        self.assertFalse(torch.equal(clean[:, 1:], rgba[:, 1:]))
        expected_histogram = noise.tone_histogram(rgba[0, 1:], 3)
        self.assertEqual(noise.tone_histogram(rgba[0], 4), expected_histogram)

    def test_distribution_and_strength(self):
        gray = torch.full((1, 120, 160, 3), .5)
        kwargs = {"seed": 9, "tone_adaptive": False}
        uniform = noise.add_noise(gray, strength=10, distribution="uniform", **kwargs)[..., 0] - .5
        gaussian = noise.add_noise(gray, strength=10, **kwargs)[..., 0] - .5
        faint = noise.add_noise(gray, strength=.1, **kwargs)[..., 0] - .5
        self.assertLessEqual(uniform.abs().max().item(), .100001)
        self.assertGreater((gaussian.abs() > .1).float().mean().item(), .05)
        self.assertAlmostEqual(uniform.std().item(), gaussian.std().item(), delta=.003)
        self.assertAlmostEqual(gaussian.std().item() / faint.std().item(), 100, delta=.01)

    def test_tone_curve_has_no_bands_for_four_histograms(self):
        ramp = torch.linspace(0, 1, 4097)
        fixtures = {
            "高中调": .44 + .53 * ramp.pow(.65),
            "高低调": .04 + .92 * torch.sigmoid(18 * (ramp - .40)),
            "中低调": .06 + .64 * ramp.pow(1.15),
            "中高调": .32 + .57 * ramp.pow(.85),
        }
        anchors_by_grade = []
        for name, light in fixtures.items():
            with self.subTest(tone=name):
                histogram = noise.tone_histogram(light.reshape(1, -1, 1).expand(-1, -1, 3), 1)
                self.assertEqual(sum(histogram), len(light))
                anchors = noise.tone_anchors(histogram)
                anchors_by_grade.append(anchors)
                weights = noise.tone_weight(ramp, anchors)
                self.assertEqual((weights[0].item(), weights[-1].item()), (0, 0))
                self.assertLess(weights.diff().abs().max().item(), .004)
                shadows, midtones, highlights = noise.tone_weight(torch.tensor([.2, .49, .84]), anchors)
                self.assertGreater(shadows, midtones)
                self.assertGreater(midtones, highlights)
        self.assertEqual(len(set(anchors_by_grade)), len(fixtures))

    def test_adaptive_strength_matches_curve_without_tinting_endpoints(self):
        shades = torch.tensor([0., .2, .49, .84, 1.])
        image = shades.reshape(1, 1, -1, 1).expand(1, 1000, -1, 3)
        anchors = noise.tone_anchors(noise.tone_histogram(image[0], 20))
        args = {"strength": 6, "distribution": "uniform", "monochrome": False, "seed": 23}
        output = noise.add_noise(image, **args)
        unweighted = noise.add_noise(image, tone_adaptive=False, **args)
        expected = (unweighted - image) * noise.tone_weight(shades, anchors).reshape(1, 1, -1, 1)
        self.assertTrue(torch.allclose(output - image, expected, atol=1e-7))


if __name__ == "__main__":
    unittest.main()
