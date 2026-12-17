"""Media-key shortcut contracts and feedback scenario wiring."""
import json
from pathlib import Path
import unittest

from settings_shortcuts import bindings

ROOT = Path(__file__).resolve().parents[1]


class ShellFeedbackContractTests(unittest.TestCase):
    def test_native_scenario_uses_the_shared_production_renderer(self):
        scenario = json.loads((ROOT / 'scripts/vm/scenarios/desktop-feedback.json').read_text())
        self.assertEqual(scenario['duration'], 5.8)
        self.assertIn('shell_feedback.sh" --demo', scenario['steps'][0]['command'])

    def test_existing_media_key_identities_and_repeat_behavior_are_preserved(self):
        _lines, groups = bindings(ROOT)
        expected = {
            '0d45c57588e1565c': ('XF86AudioRaiseVolume', 'output up'),
            'b22e950c8f07b8a0': ('XF86AudioLowerVolume', 'output down'),
            'f2f3040df1fddc77': ('XF86AudioMute', 'output mute'),
            '870af941912d49c7': ('XF86AudioMicMute', 'microphone mute'),
            '586b3521a35e19bc': ('XF86MonBrightnessUp', 'brightness up'),
            '6b4c46f6de89fb1a': ('XF86MonBrightnessDown', 'brightness down'),
        }
        for identity, (key, action) in expected.items():
            with self.subTest(identity=identity):
                binding = groups[identity][0]
                self.assertEqual(binding['key'], key)
                self.assertIn('shell_feedback.sh', binding['tail'])
                self.assertIn(action, binding['tail'])
                self.assertEqual(binding['kind'], 'bindel')

    def test_shortcut_picker_keeps_friendly_labels_for_feedback_actions(self):
        from shortcuts import load_shortcuts
        entries = {entry.binding_id: entry.name for entry in load_shortcuts(ROOT)}
        self.assertEqual(entries['0d45c57588e1565c'], 'Volume up')
        self.assertEqual(entries['b22e950c8f07b8a0'], 'Volume down')
        self.assertEqual(entries['f2f3040df1fddc77'], 'Mute audio')
        self.assertEqual(entries['870af941912d49c7'], 'Mute microphone')
        self.assertEqual(entries['586b3521a35e19bc'], 'Brightness up')
        self.assertEqual(entries['6b4c46f6de89fb1a'], 'Brightness down')


if __name__ == '__main__':
    unittest.main()
