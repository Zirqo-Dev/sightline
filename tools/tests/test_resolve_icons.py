"""GeckoTerminal icon lookups wait at least 3 seconds. SVG handling stays the original write."""
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))


class ResolveIconsPace(unittest.TestCase):
    def test_geckoterminal_pause_is_at_least_three_seconds(self):
        src = open(os.path.join(ROOT, "tools", "resolve-icons.py"), encoding="utf-8").read()
        self.assertNotIn('src="geckoterminal", pause=2.1', src)
        self.assertEqual(src.count('src="geckoterminal", pause=3.0'), 4)
        self.assertNotIn("sanitize_svg", src)
        self.assertIn('if b.lstrip()[:5] in (b"<svg ", b"<?xml"):', src)
        self.assertIn("p.write_bytes(b)", src)


if __name__ == "__main__":
    unittest.main()
