"""Guards for the App Store listing.

The Odoo Apps Store sanitizes static/description/index.html with the same style
whitelist as odoo.tools.mail. Any other CSS property (background, box-shadow,
flex, overflow...) is silently removed, which breaks the page. These tests keep
the listing within what the store renders, and check every image exists.
"""
import os
import re

from odoo.tests import BaseCase, tagged
from odoo.tools.mail import _Cleaner

DESCRIPTION = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "description")


@tagged("post_install", "-at_install")
class TestAppStoreDescription(BaseCase):

    def _html(self):
        with open(os.path.join(DESCRIPTION, "index.html"), encoding="utf-8") as handle:
            return handle.read()

    def test_styles_survive_store_sanitizer(self):
        whitelist = set(_Cleaner._style_whitelist)
        stripped = set()
        for style in re.findall(r'style="([^"]*)"', self._html()):
            for prop, _value in _Cleaner._style_re.findall(style):
                if prop.lower() not in whitelist:
                    stripped.add(prop.lower())
        self.assertFalse(stripped, f"CSS properties the App Store removes: {sorted(stripped)}")

    def test_images_exist_and_are_light(self):
        sources = re.findall(r'<img[^>]+src="([^"]+)"', self._html())
        self.assertTrue(sources)
        for src in sources:
            self.assertFalse(src.startswith(("http:", "/", "data:")), f"Use a path relative to static/description: {src}")
            path = os.path.join(DESCRIPTION, src)
            self.assertTrue(os.path.isfile(path), f"Missing description image: {src}")
            self.assertLess(os.path.getsize(path), 1024 * 1024, f"Image over 1 MB: {src}")

    def test_no_scripts_or_external_styles(self):
        html = self._html().lower()
        for forbidden in ("<script", "<style", "<link", "<iframe", "javascript:"):
            self.assertNotIn(forbidden, html)
