import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts/vm'))
import visual
import visual_guest


class VisualTests(unittest.TestCase):
    def setUp(self):
        self.spec = dict(schema=1, name='sample', duration=2, steps=[dict(at=.1, label='change', command='true')])
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_scenario_rejects_unbounded_and_ambiguous_inputs(self):
        invalid = [dict(duration=float('nan')), dict(duration=90), dict(fps=300), dict(setup=['x']*11),
                   dict(steps=[]), dict(steps=[dict(at=-1, label='bad', command='true')]),
                   dict(steps=[dict(at=1, label='a', command='true'), dict(at=.5, label='b', command='true')]),
                   dict(region=[0, 0, 10, 0]), dict(extraneous='ignored'), dict(expect_change='yes')]
        for update in invalid:
            with self.subTest(update=update), self.assertRaises(ValueError):
                visual.validate({**self.spec, **update})
        self.assertEqual(visual.validate(self.spec)['fps'], 30)

    def test_blank_stale_and_changing_frames_have_distinct_results(self):
        frames = []
        for i in range(3):
            image = Image.new('RGB', (80, 60), '#222222')
            ImageDraw.Draw(image).rectangle((i*15, 10, i*15+10, 40), fill='white')
            path = self.root/f'{i}.png'
            image.save(path)
            frames.append(path)
        moving = visual.review_frames(frames, [0, .5, 1], self.root/'sheet.png', True)
        self.assertTrue(moving['valid'])
        self.assertEqual(moving['quality'], 'not_scored')
        stale = visual.review_frames([frames[0]]*3, [0, .5, 1], self.root/'sheet.png', True)
        self.assertFalse(stale['valid'])
        static = visual.review_frames([frames[0]], [0], self.root/'sheet.png', False)
        self.assertTrue(static['valid'])
        Image.new('RGB', (80, 60)).save(frames[0])
        self.assertTrue(visual.review_frames([frames[0]], [0], self.root/'sheet.png')['blank'])

    def test_guest_runs_cleanup_after_step_failure_without_starting_recorder(self):
        spec = visual.validate({**self.spec, 'cleanup':['restore-me']})
        def command(text, timeout=5):
            if text == 'hyprctl monitors -j':
                return json.dumps([dict(name='test', focused=True)])
            if text == 'true':
                raise RuntimeError('fixture step failed')
            return ''
        with patch.object(visual_guest, 'command', side_effect=command) as execute, patch.object(visual_guest, 'service_sample', return_value=None), patch.object(visual_guest.subprocess, 'Popen') as recorder:
            result = visual_guest.run(spec, 'observe')
        self.addCleanup(__import__('shutil').rmtree, result['directory'])
        self.assertIn('fixture step failed', result['error'])
        self.assertEqual(result['cleanup'][0]['result'], 'passed')
        self.assertIn(unittest.mock.call('restore-me'), execute.call_args_list)
        recorder.assert_not_called()

    def test_foreign_or_changed_source_is_refused_before_guest_commands(self):
        import deployment
        import lab
        scenario = self.root/'scenario.json'
        scenario.write_text(json.dumps(self.spec))
        with patch.object(deployment, 'require_checkout'), patch.object(lab, 'source_manifest', return_value={'files':{'changed':{}}, 'sha256':'new'}), patch.object(deployment, 'read', return_value={'files':{}}), patch.object(lab, 'desktop_command') as guest:
            with self.assertRaisesRegex(RuntimeError, 'Source changed'):
                visual.run(scenario, 'observe', self.root)
            guest.assert_not_called()

    def test_shipped_scenarios_pass_schema_validation(self):
        scenarios = sorted((Path(__file__).resolve().parents[1] / 'scripts/vm/scenarios').glob('*.json'))
        self.assertGreaterEqual(len(scenarios), 4)
        for scenario in scenarios:
            with self.subTest(scenario=scenario.name):
                visual.validate(json.loads(scenario.read_text(encoding='utf-8')))

    def test_command_deadline_kills_ordinary_children(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            visual_guest.command('sleep 20 & wait', timeout=.05)


if __name__ == '__main__':
    unittest.main()
