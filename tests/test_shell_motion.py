"""Spring continuity and center arbitration independent of the native widgets."""
import unittest
from shell_motion import (
    CENTER_WIDTH_MAX, CENTER_WIDTH_MIN, SPRINGS, Spring,
    bind_reduced_motion_class, bind_transition, center_width_target,
    transition_duration, watch_animations,
)
from shell_status import center_content
from settings_schema import CURRENT_SCHEMA, migrate
from shell_preferences import DEFAULTS, validate


class ShellMotionTests(unittest.TestCase):
    def test_center_width_is_bounded_empty_is_zero_and_uses_selection_character(self):
        self.assertEqual(center_width_target(20), CENTER_WIDTH_MIN)
        self.assertEqual(center_width_target(247.2), 248)
        self.assertEqual(center_width_target(900), CENTER_WIDTH_MAX)
        self.assertEqual(center_width_target(240, has_content=False), 0)
        self.assertEqual(SPRINGS['center_width'], SPRINGS['selection'])

        spring = Spring.from_profile(CENTER_WIDTH_MIN, 'center_width')
        spring.retarget(CENTER_WIDTH_MAX)
        for _ in range(8):
            spring.step(1/60)
        velocity = spring.velocity
        spring.retarget(CENTER_WIDTH_MIN)
        self.assertEqual(spring.velocity, velocity)
        self.assertGreater(spring.velocity, 0)
        for _ in range(180):
            if not spring.step(1/60):
                break
        self.assertEqual((spring.value, spring.velocity), (CENTER_WIDTH_MIN, 0))

    def test_center_width_target_rejects_nonfinite_measurements(self):
        with self.assertRaises(ValueError):
            center_width_target(float('nan'))

    def test_workspace_spring_overshoots_and_then_stops_exactly(self):
        spring = Spring(30); spring.target = 54
        values = []
        for _ in range(180):
            moving = spring.step(1/60)
            values.append(spring.value)
            if not moving:
                break
        self.assertGreater(max(values), 55)
        self.assertLess(max(values), 60)
        self.assertFalse(moving)
        self.assertEqual((spring.value, spring.velocity), (54, 0))
        self.assertLess(len(values), 120)

    def test_reversal_preserves_velocity_and_slow_frames_are_stable(self):
        spring = Spring(30); spring.target = 54
        for _ in range(5):spring.step(1/60)
        velocity = spring.velocity
        spring.target = 30
        self.assertEqual(spring.velocity, velocity)
        spring.step(1/1000)
        self.assertGreater(spring.velocity, 0)
        spring.step(5)
        self.assertEqual(spring.value, 30)
        self.assertEqual(spring.velocity, 0)

    def test_exact_spring_is_refresh_rate_independent(self):
        outcomes = []
        for hz in (30, 60, 120, 144):
            spring = Spring(0)
            spring.retarget(1)
            elapsed = 0.
            while elapsed < .24:
                delta = min(1 / hz, .24 - elapsed)
                spring.step(delta)
                elapsed += delta
            outcomes.append((spring.value, spring.velocity))
        for value, velocity in outcomes[1:]:
            self.assertAlmostEqual(value, outcomes[0][0], places=11)
            self.assertAlmostEqual(velocity, outcomes[0][1], places=11)

    def test_critical_and_overdamped_springs_are_stable(self):
        for damping in (20., 28.):  # critical and overdamped for k=100
            spring = Spring(0, stiffness=100, damping=damping)
            spring.retarget(10)
            values = [spring.value]
            for _ in range(180):
                moving = spring.step(1 / 60)
                values.append(spring.value)
                if not moving:
                    break
            self.assertFalse(moving)
            self.assertEqual((spring.value, spring.velocity), (10, 0))
            self.assertTrue(all(0 <= value <= 10 for value in values))

    def test_unit_tolerances_keep_companion_scale_animating_through_hover_exit(self):
        position = Spring.from_profile(0, 'companion_position')
        scale = Spring.from_profile(1, 'companion_scale')
        position.retarget(6)
        scale.retarget(1.14)
        scale_samples = []
        for _ in range(60):
            position.step(1 / 60)
            scale_moving = scale.step(1 / 60)
            scale_samples.append(scale.value)
            if not scale_moving:
                break
        self.assertGreater(max(scale_samples), 1.14)
        self.assertLess(max(scale_samples), 1.16)
        self.assertGreaterEqual(len(scale_samples), 20)
        self.assertLess(len(scale_samples), 60)
        self.assertEqual((scale.value, scale.velocity), (1.14, 0))
        scale = Spring.from_profile(1, 'companion_scale')
        scale.retarget(1.14)
        for _ in range(6):
            scale.step(1 / 60)
        hover_velocity = scale.velocity
        position.retarget(0)
        scale.retarget(1)
        self.assertGreater(hover_velocity, 0)
        self.assertEqual(scale.velocity, hover_velocity)
        self.assertTrue(scale.step(1 / 60))
        self.assertGreater(scale.value, 1)
        scale.snap(scale.target)  # Same cancellation used when reduced motion turns on.
        self.assertEqual((scale.value, scale.velocity), (1, 0))

    def test_stalled_frame_snaps_and_settled_spring_stays_exact(self):
        spring = Spring(0)
        spring.retarget(12)
        self.assertFalse(spring.step(.75))
        self.assertEqual((spring.value, spring.velocity), (12, 0))
        self.assertFalse(spring.step(1 / 60))

    def test_spring_rejects_invalid_physics_and_nonfinite_input(self):
        for options in ({'stiffness': 0}, {'stiffness': 10001},
                        {'damping': -1}, {'damping': 201},
                        {'value_tolerance': 0}, {'velocity_tolerance': -1}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                Spring(0, **options)
        spring = Spring(0)
        with self.assertRaises(ValueError):
            spring.retarget(float('nan'))
        with self.assertRaises(ValueError):
            spring.step(float('inf'))

    def test_shared_transition_policy_and_live_setting_lifecycle(self):
        self.assertEqual(transition_duration('page_change'), 155)
        self.assertEqual(transition_duration('content_change'), 145)
        self.assertEqual(transition_duration('content_change', False), 0)

        class Settings:
            def __init__(self):
                self.enabled = True
                self.handlers = {}
                self.next_handler = 1
            def get_property(self, _name):
                return self.enabled
            def connect(self, _signal, callback):
                handler = self.next_handler
                self.next_handler += 1
                self.handlers[handler] = callback
                return handler
            def disconnect(self, handler):
                self.handlers.pop(handler)
            def change(self, enabled):
                self.enabled = enabled
                for callback in tuple(self.handlers.values()):
                    callback(self, None)

        class Preference:
            def __init__(self):
                self.enabled = True
                self.handlers = {}
                self.next_handler = 1
            def get_boolean(self, _name):
                return self.enabled
            def connect(self, _signal, callback):
                handler = self.next_handler
                self.next_handler += 1
                self.handlers[handler] = callback
                return handler
            def disconnect(self, handler):
                self.handlers.pop(handler)
            def change(self, enabled):
                self.enabled = enabled
                for callback in tuple(self.handlers.values()):
                    callback(self, 'enable-animations')

        class Widget:
            def __init__(self):
                self.mapped = False
                self.handlers = {}
                self.classes = set()
                self.next_handler = 1
            def get_mapped(self):
                return self.mapped
            def set_transition_duration(self, duration):
                self.duration = duration
            def add_css_class(self, name):
                self.classes.add(name)
            def remove_css_class(self, name):
                self.classes.discard(name)
            def connect(self, signal, callback):
                handler = self.next_handler
                self.next_handler += 1
                self.handlers[handler] = (signal, callback)
                return handler
            def disconnect(self, handler):
                self.handlers.pop(handler)
            def emit(self, signal):
                if signal == 'map':
                    self.mapped = True
                elif signal == 'unmap':
                    self.mapped = False
                for name, callback in tuple(self.handlers.values()):
                    if name == signal:
                        callback(self)

        settings, preference, widget, states = Settings(), Preference(), Widget(), []
        binding = watch_animations(
            widget, states.append, settings_getter=lambda: settings,
            preference_getter=lambda: preference)
        self.assertEqual(states, [True])
        self.assertEqual(len(settings.handlers), 0)
        self.assertEqual(len(preference.handlers), 0)
        widget.emit('map')
        self.assertEqual(len(settings.handlers), 1)
        self.assertEqual(len(preference.handlers), 1)
        preference.change(False)
        self.assertEqual(states[-1], False)
        settings.change(False)
        preference.change(True)
        self.assertEqual(states[-1], False)
        settings.change(False)
        self.assertEqual(states[-1], False)
        widget.emit('unmap')
        self.assertEqual(len(settings.handlers), 0)
        self.assertEqual(len(preference.handlers), 0)
        widget.emit('map')
        self.assertEqual(len(settings.handlers), 1)
        self.assertEqual(len(preference.handlers), 1)
        binding.close()
        self.assertEqual(len(settings.handlers), 0)
        self.assertEqual(len(preference.handlers), 0)
        self.assertEqual(widget.handlers, {})

        settings.change(True)
        transition_widget = Widget()
        transition = bind_transition(transition_widget, 'page_change',
                                    settings_getter=lambda: settings)
        self.assertEqual(transition_widget.duration, 155)
        transition_widget.emit('map')
        settings.change(False)
        self.assertEqual(transition_widget.duration, 0)
        settings.change(True)
        self.assertEqual(transition_widget.duration, 155)
        transition.close()

        class_widget = Widget()
        class_binding = bind_reduced_motion_class(
            class_widget, settings_getter=lambda: settings)
        self.assertNotIn('reduced-motion', class_widget.classes)
        class_widget.emit('map')
        settings.change(False)
        self.assertIn('reduced-motion', class_widget.classes)
        settings.change(True)
        self.assertNotIn('reduced-motion', class_widget.classes)
        class_widget.emit('unmap')
        class_binding.close()

    def test_playing_media_wins_and_paused_media_yields(self):
        monitor = {'id':0,'activeWorkspace':{'id':4}}
        window = {'monitor':0,'workspace':{'id':4},'title':'Editor'}
        media = {'playing':True,'title':'Song','artist':'Artist'}
        self.assertEqual(center_content(window,monitor,media),('media','Artist · Song'))
        media['playing']=False
        self.assertEqual(center_content(window,monitor,media),('title','Editor'))
        self.assertEqual(center_content({},monitor,media),('',''))
        window['workspace']['id']=1
        self.assertEqual(center_content(window,monitor,media),('',''))

    def test_schema_seven_keeps_existing_battery_choices_and_adds_blur(self):
        for layout in ('beside','inside','icon'):
            old={'schema_version':7,'shell':{'battery_layout':layout,'translucent':False},'extension':[1]}
            new=migrate(old)
            self.assertEqual(new['schema_version'],CURRENT_SCHEMA)
            self.assertEqual(new['shell']['battery_layout'],layout)
            self.assertFalse(new['shell']['translucent'])
            self.assertEqual(new['shell']['blur_size'],7)
            self.assertEqual(new['extension'],[1])
            self.assertEqual(migrate(new),new)
        self.assertEqual(DEFAULTS['battery_layout'],'inside')
        for value in (0,7,20):self.assertEqual(validate({'blur_size':value})['blur_size'],value)
        for value in (-1,21,True):
            with self.assertRaises(ValueError):validate({'blur_size':value})

    def test_workspace_gradient_uses_both_loaded_theme_accents(self):
        import json, tempfile
        from pathlib import Path
        from gtk_menu import load_palette
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'palette.json'
            path.write_text(json.dumps({'primary':'#77dfbf','blue':'#83baf2'}))
            palette = load_palette(path)
            self.assertEqual(palette['primary'], '#77dfbf')
            self.assertEqual(palette['blue'], '#83baf2')
