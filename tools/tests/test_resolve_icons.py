"""Third-party SVG logos are sanitized before they are written."""
import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SPEC = importlib.util.spec_from_file_location("resolve_icons", os.path.join(ROOT, "tools", "resolve-icons.py"))
icons = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(icons)


class SanitizeSvg(unittest.TestCase):
    def test_script_and_handler_are_removed(self):
        raw = (
            b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)">'
            b'<script>alert(1)</script><circle cx="1" cy="1" r="1"/></svg>'
        )
        clean = icons.sanitize_svg(raw).decode("utf-8")
        self.assertNotIn("script", clean.lower())
        self.assertNotIn("onload", clean.lower())
        self.assertIn("circle", clean)

    def test_javascript_href_is_removed(self):
        raw = b'<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"><circle cx="1" cy="1" r="1"/></a></svg>'
        clean = icons.sanitize_svg(raw).decode("utf-8")
        self.assertNotIn("javascript:", clean.lower())
        self.assertIn("circle", clean)

    def test_unreadable_markup_is_rejected(self):
        self.assertIsNone(icons.sanitize_svg(b"<svg><script>"))
        self.assertIsNone(icons.sanitize_svg(b"not svg"))

    def test_geckoterminal_pause_is_at_least_three_seconds(self):
        src = open(os.path.join(ROOT, "tools", "resolve-icons.py"), encoding="utf-8").read()
        self.assertNotIn('src="geckoterminal", pause=2.1', src)
        self.assertIn('src="geckoterminal", pause=3.0', src)


if __name__ == "__main__":
    unittest.main()
