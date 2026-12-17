"""Settings search uses the same matching for page names and control rows."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from settings_search import matches, tokens


class SettingsSearchTests(unittest.TestCase):
    def test_normalizes_punctuation_case_and_accents(self):
        self.assertEqual(tokens('  Écran / AMBIENT! '), ['ecran', 'ambient'])
        self.assertTrue(matches(tokens('ambi scre'), 'Ambient screen · Screensaver'))
        self.assertFalse(matches(tokens('ambi keyboard'), 'Ambient screen · Screensaver'))

    def test_typo_matching_is_optional(self):
        query = tokens('scrensaver')
        self.assertFalse(matches(query, 'Ambient screen · Screensaver'))
        self.assertTrue(matches(query, 'Ambient screen · Screensaver', fuzzy=True))
        self.assertFalse(matches(query, 'Keyboard shortcuts', fuzzy=True))
