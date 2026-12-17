"""Legacy theme upgrade preserves values and emits typed Lua rules."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from hyprland_theme_migration import convert
from hyprland_lua_config import config_call


class ThemeMigrationTests(unittest.TestCase):
    def test_boolean_rules_are_not_strings_and_colours_are_preserved(self):
        text = '''general {
  col.active_border = rgba(123456ff) rgba(abcdefaa) 35deg
}
layerrule = blur on, no_anim off, ignore_alpha 0.05, match:namespace ^glass-.*$
'''
        rendered = convert(text)
        self.assertIn('["blur"] = true', rendered)
        self.assertIn('["no_anim"] = false', rendered)
        self.assertIn('["ignore_alpha"] = 0.05', rendered)
        self.assertIn('"rgba(abcdefaa)"', rendered)
        self.assertIn('["angle"] = 35.0', rendered)

    def test_unknown_rule_and_invalid_boolean_are_rejected(self):
        for text in ('layerrule = blur maybe, match:namespace foo',
                     'layerrule = unknown on, match:namespace foo',
                     'layerrule = blur on'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                convert(text)

    def test_all_builtin_themes_are_native_lua(self):
        configs = list((ROOT / 'themes').glob('*/hyprland*.lua'))
        self.assertGreaterEqual(len(configs), 18)
        for path in configs:
            with self.subTest(path=path):
                self.assertNotIn('["blur"] = "on"', path.read_text())

    def test_existing_numeric_and_string_preferences_keep_their_types(self):
        rendered = config_call({'input:sensitivity': 0.5, 'input:repeat_delay': 250,
                                'input:left_handed': 'false', 'input:kb_layout': 'de'})
        self.assertIn('["input.sensitivity"] = 0.5', rendered)
        self.assertIn('["input.repeat_delay"] = 250', rendered)
        self.assertIn('["input.left_handed"] = false', rendered)
        self.assertIn('["input.kb_layout"] = "de"', rendered)


if __name__ == '__main__':
    unittest.main()
