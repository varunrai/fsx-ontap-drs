"""Static checks on the web assets (stdlib unittest; no browser)."""

import os
import re
import unittest

WEB = os.path.join(os.path.dirname(__file__), "..", "web")


def read(name):
    with open(os.path.join(WEB, name), encoding="utf-8") as f:
        return f.read()


class HiddenViewsTest(unittest.TestCase):
    def test_id_display_rules_cannot_override_the_hidden_attribute(self):
        """#106: `#view-readiness { display: flex }` beats `main[hidden] { display: none }` (an id outranks an
        attribute selector), so the hidden view was still drawn under the DR status tab. Any element that starts
        hidden and has an id-based display rule needs its own `#id[hidden] { display: none }`."""
        html, css = read("index.html"), read("style.css")
        hidden_ids = re.findall(r'<\w+\b(?=[^>]*\bhidden\b)[^>]*\bid="([^"]+)"', html)
        self.assertIn("view-readiness", hidden_ids)  # the test must be looking at the right elements
        for hid in hidden_ids:
            sets_display = re.search(r"(?:^|\})\s*#%s\s*\{[^}]*\bdisplay\s*:" % re.escape(hid), css)
            if sets_display:
                self.assertRegex(css, r"#%s\[hidden\]\s*\{[^}]*display\s*:\s*none" % re.escape(hid),
                                 f"#{hid} sets display but has no #{hid}[hidden] override")


if __name__ == "__main__":
    unittest.main()
