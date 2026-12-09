import unittest

from app.core import paths
from app.ui.theme import (PALETTE_COLORS, accent_colors, build_stylesheet, contrast_ratio,
                          luminance, mix_colors, normalize_hex, readable_foreground,
                          selection_colors, status_colors)


class ThemeTests(unittest.TestCase):
    def test_light_theme_contains_fluent_style_anchors(self):
        sheet = build_stylesheet("light", "#0067c0")
        for fragment in (
            "QFrame#panel", "QFrame#headerSeparator", "QFrame#headerRowSeparator",
            "QTableWidget#itemsList::item", "border-radius: 12px", "QComboBox::down-arrow",
            "QTabBar::tab:selected", "QListWidget#settingsTabs::item:selected",
            "QScrollBar::handle:vertical", "QMenu::item:selected",
            "#0067c0", "#ffffff",
        ):
            self.assertIn(fragment, sheet)

    def test_dark_theme_uses_neutral_surface_and_accent_selection(self):
        # TZ 9.4: light and dark stay neutral — only the color theme tints.
        sheet = build_stylesheet("dark", "#6f42c1")
        self.assertIn("#202020", sheet)
        self.assertIn("#6f42c1", sheet)
        self.assertNotIn("#f2ebfb", sheet)  # the light selection bg must not leak

    def test_unknown_accent_falls_back_to_blue_with_theme_arrows(self):
        sheet = build_stylesheet("light", "not-a-color")
        self.assertIn("#0067c0", sheet)
        self.assertIn("arrow_down_light.svg", sheet)
        self.assertIn("arrow_up_light.svg", sheet)
        dark = build_stylesheet("dark", "missing")
        self.assertIn("arrow_down_dark.svg", dark)
        self.assertIn("arrow_up_dark.svg", dark)
        for name in ("arrow_down_light.svg", "arrow_down_dark.svg",
                     "arrow_up_light.svg", "arrow_up_dark.svg"):
            self.assertTrue((paths.ASSETS_IMAGES / name).exists(), name)

    def test_color_normalization_accepts_only_six_digit_hex(self):
        for invalid in ("blue", "pink", "nonsense", "#abc", "#abcdef00"):
            with self.subTest(invalid=invalid):
                self.assertEqual(normalize_hex(invalid), "#0067c0")
        self.assertEqual(normalize_hex("invalid", "#123456"), "#123456")
        self.assertEqual(normalize_hex("#ABCDEF"), "#abcdef")

    def test_mix_and_luminance_helpers(self):
        self.assertEqual(mix_colors("#000000", "#ffffff", 1.0), "#ffffff")
        self.assertEqual(mix_colors("#000000", "#ffffff", 0.0), "#000000")
        self.assertEqual(luminance("#000000"), 0.0)
        self.assertEqual(luminance("#ffffff"), 1.0)
        self.assertAlmostEqual(contrast_ratio("#000000", "#ffffff"), 21.0)
        self.assertLess(luminance("#202020"), luminance("#f3f3f3"))

    def test_palette_foregrounds_meet_wcag_aa_on_primary_states(self):
        for color in PALETTE_COLORS:
            roles = accent_colors(color)
            for state in ("primary", "hover", "pressed"):
                with self.subTest(color=color, state=state):
                    foreground = readable_foreground(roles[state])
                    self.assertIn(foreground, {"#000000", "#ffffff"})
                    self.assertGreaterEqual(contrast_ratio(roles[state], foreground), 4.5)
        self.assertEqual(readable_foreground("#847545"), "#000000")

    def test_accent_colors_derive_all_roles_from_any_hex(self):
        roles = accent_colors("#123456")
        self.assertEqual(roles["primary"], "#123456")
        for key in ("hover", "pressed", "light_bg", "light_fg", "dark_bg", "dark_fg"):
            self.assertIn(key, roles)

    def test_color_theme_tints_surfaces_with_the_base_color(self):
        # TZ 9.4: the third theme paints the whole surface set with the base
        # color; light and dark only take a subtle tint.
        tinted = mix_colors("#f3f3f3", "#107c41", 0.42)
        sheet = build_stylesheet("color", "#107c41", base_color="#107c41")
        self.assertIn(tinted, sheet)
        plain = build_stylesheet("light", "#107c41")
        self.assertNotIn(tinted, plain)

    def test_article_selection_color_has_readable_foreground(self):
        sheet = build_stylesheet(article_selection_color="#123456")
        selected = sheet.split("QTableWidget#itemsList::item:selected", 1)[1].split("}", 1)[0]
        self.assertIn("background: #123456;", selected)
        self.assertIn("color: #ffffff;", selected)
        self.assertEqual(selection_colors(custom_color="#ffffff"), ("#ffffff", "#000000"))
        self.assertEqual(selection_colors("light", "#0067c0"), selection_colors("color", "#0067c0"))

    def test_article_selection_foregrounds_meet_wcag_aa_for_all_accents(self):
        for theme in ("light", "dark", "color"):
            for accent in PALETTE_COLORS:
                for custom in ("", "#847545", "#ffffff"):
                    with self.subTest(theme=theme, accent=accent, custom=custom):
                        background, foreground = selection_colors(theme, accent, custom)
                        self.assertGreaterEqual(contrast_ratio(background, foreground), 4.5)

    def test_general_selection_foregrounds_meet_wcag_aa_for_all_accents(self):
        for theme in ("light", "dark", "color"):
            for accent in (*PALETTE_COLORS, "#ffffff", "#00ff00", "#ffff00"):
                with self.subTest(theme=theme, accent=accent):
                    background, foreground = selection_colors(theme, accent)
                    self.assertGreaterEqual(contrast_ratio(background, foreground), 4.5)
                    sheet = build_stylesheet(theme, accent)
                    checked = sheet.split("QPushButton:checked", 1)[1].split("}", 1)[0]
                    self.assertIn(f"background: {background};", checked)
                    self.assertIn(f"color: {foreground};", checked)

    def test_status_colors_follow_settings_with_theme_defaults(self):
        self.assertEqual(status_colors("", "", "light"), ("#187344", "#b42318"))
        self.assertEqual(status_colors("", "", "dark"), ("#3fb96f", "#ff7a7a"))
        self.assertEqual(status_colors("#0067c0", "#0067c0", "light"),
                         ("#0067c0", "#0067c0"))


if __name__ == "__main__":
    unittest.main()
