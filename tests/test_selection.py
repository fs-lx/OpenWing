import unittest

from wing import catalog


class Selection(unittest.TestCase):
    def test_intersection_preserves_priority_and_ignores_unreviewed_models(self):
        self.assertTrue(hasattr(catalog, "available"))
        ids = [
            "opencode/unknown-free",
            "opencode/iceman-free",
            "opencode/big-pickle",
            "other/iceman-free",
            "opencode/deepseek-v4.1-flash-free",
            "opencode/iceman-free",
        ]
        self.assertEqual(catalog.available(ids), [ids[4], ids[1], ids[2]])

    def test_effort_uses_live_post_selection_options(self):
        levels = ["low", "high", "max", "default"]
        self.assertEqual(catalog.effort("medium", levels), "low")
        self.assertEqual(catalog.effort("xhigh", levels), "high")
        self.assertEqual(catalog.effort("none", levels), "default")
        self.assertEqual(catalog.effort("none", ["none", "high"]), "none")
        self.assertIsNone(catalog.effort("max", []))
        with self.assertRaises(ValueError):
            catalog.effort("turbo", levels)

    def test_do_not_strengthen_reasoning(self):
        self.assertEqual(catalog.effort("low", ["high", "default"]), "default")
