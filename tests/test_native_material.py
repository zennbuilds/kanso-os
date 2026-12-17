from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "native/material/control.py"
spec = importlib.util.spec_from_file_location("native_material_control", SOURCE)
control = importlib.util.module_from_spec(spec)
spec.loader.exec_module(control)


class NativeMaterialTests(unittest.TestCase):
    def profile(self):
        dependencies = {"Aquamarine": "0.16.0", "Hyprutils": "0.14.5", "Hyprgraphics": "0.8.0", "Hyprcursor": "0.1.14", "Hyprlang": "0.6.8"}
        built = {"schema": 1, "commit": control.SUPPORTED_COMMIT, "headers_clean": True, "compiler": "16.2.1 20260810", "dependencies": dependencies}
        running = {"commit": built["commit"], "dirty": False, "abiHash": built["commit"] + "_aq_0.16_hu_0.14_hg_0.8_hc_0.1_hlg_0.6"}
        for name, version in dependencies.items():
            running["build" + name] = running["system" + name] = version
        return built, running

    def test_compatible_profile_and_rejections(self):
        built, running = self.profile()
        control.compatible(built, running, built["compiler"])
        cases = [({"commit": "different"}, built["compiler"]), ({"dirty": True}, built["compiler"]), ({"abiHash": "different"}, built["compiler"]), ({}, "clang"), ({"systemHyprutils": "0.14.3"}, built["compiler"])]
        for changes, compiler in cases:
            with self.subTest(changes=changes, compiler=compiler):
                with self.assertRaises(ValueError):
                    control.compatible(built, running | changes, compiler)
        for changes in ({"schema": 2}, {"headers_clean": False}, {"headers_clean": None}):
            with self.subTest(build=changes), self.assertRaises(ValueError):
                control.compatible(deepcopy(built) | changes, running, built["compiler"])

    def test_modified_binary_cannot_reach_hyprctl(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "native-material.so").write_bytes(b"modified")
            (directory / "build.json").write_text(json.dumps({"files": {"native-material.so": "incorrect"}}))
            with patch.object(control, "run") as run:
                with self.assertRaises(ValueError):
                    control.preflight(directory)
                run.assert_not_called()

    def test_remove_preserves_changed_artifacts_before_disable(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            plugin = directory / "native-material.so"; plugin.write_bytes(b"original")
            (directory / "build.json").write_text(json.dumps({"files": {plugin.name: control.sha(plugin)}}))
            plugin.write_bytes(b"changed")
            with patch.object(control, "disable") as disable:
                with self.assertRaises(ValueError):
                    control.remove(directory)
                disable.assert_not_called()
            self.assertEqual(plugin.read_bytes(), b"changed")

    def test_remove_only_owned_files_and_reject_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            plugin = directory / "native-material.so"; plugin.write_bytes(b"original")
            unrelated = directory / "notes.txt"; unrelated.write_text("keep")
            receipt = directory / "build.json"
            receipt.write_text(json.dumps({"files": {"../notes.txt": "bad"}}))
            with patch.object(control, "disable") as disable:
                with self.assertRaises(ValueError):
                    control.remove(directory)
                disable.assert_not_called()
                receipt.write_text(json.dumps({"files": {plugin.name: control.sha(plugin)}}))
                control.remove(directory)
                disable.assert_called_once_with(directory)
            self.assertFalse(plugin.exists()); self.assertFalse(receipt.exists())
            self.assertEqual(unrelated.read_text(), "keep")

    def test_remove_preserves_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            target = directory / "notes.txt"; target.write_bytes(b"original")
            plugin = directory / "native-material.so"; plugin.symlink_to(target)
            (directory / "build.json").write_text(json.dumps({"files": {plugin.name: control.sha(target)}}))
            with patch.object(control, "disable") as disable:
                with self.assertRaises(ValueError):
                    control.remove(directory)
                disable.assert_not_called()
            self.assertEqual(target.read_bytes(), b"original")


    def test_disable_drains_surfaces_and_managers_before_unload(self):
        states = [dict(retiring=False, surfaces=1, managers=2),
                  dict(retiring=True, surfaces=0, managers=1),
                  dict(retiring=True, surfaces=0, managers=0)]
        calls, clock = [], [0.0]
        def now():
            clock[0] += .05
            return clock[0]
        def run(*args):
            calls.append(args)
            if args == ('hyprctl', 'materialstatus'):
                return json.dumps(states.pop(0) if len(states) > 1 else states[0])
            return 'ok'
        with patch.object(control, 'loaded', return_value=True), patch.object(control, 'run', side_effect=run), \
             patch.object(control.time, 'monotonic', side_effect=now), patch.object(control.time, 'sleep'):
            control.disable(Path('/test/build'))
        self.assertIn(('hyprctl', 'dispatch', 'glassretire'), calls)
        self.assertEqual(calls[-1], ('hyprctl', 'plugin', 'unload', '/test/build/native-material.so'))
        self.assertGreaterEqual(calls.count(('hyprctl', 'materialstatus')), 5)

    def test_disable_uses_config_independent_retirement_command(self):
        clock = [0.0]
        def now():
            clock[0] += .1
            return clock[0]
        def run(*args):
            if args == ('hyprctl', 'materialstatus'):
                return json.dumps({'retiring':True, 'retire_command':True, 'surfaces':0, 'managers':0})
            return 'ok'
        with patch.object(control, 'loaded', return_value=True), patch.object(control, 'run', side_effect=run) as commands, \
             patch.object(control.time, 'monotonic', side_effect=now), patch.object(control.time, 'sleep'):
            control.disable(Path('/test/build'))
        self.assertIn(('hyprctl', 'materialretire'), [call.args for call in commands.call_args_list])
        self.assertNotIn(('hyprctl', 'dispatch', 'glassretire'), [call.args for call in commands.call_args_list])

    def test_disable_preserves_inert_module_when_client_does_not_drain(self):
        calls, clock = [], [0.0]
        def now():
            clock[0] += .25
            return clock[0]
        def run(*args):
            calls.append(args)
            return 'ok' if args == ('hyprctl', 'dispatch', 'glassretire') else json.dumps(dict(retiring=True, surfaces=0, managers=1))
        with patch.object(control, 'loaded', return_value=True), patch.object(control, 'run', side_effect=run), \
             patch.object(control.time, 'monotonic', side_effect=now), patch.object(control.time, 'sleep'):
            with self.assertRaisesRegex(ValueError, 'Rendering is off'):
                control.disable(Path('/test/build'))
        self.assertFalse(any('unload' in args for args in calls))

    def test_disable_refuses_active_legacy_clients(self):
        with patch.object(control, 'loaded', return_value=True), \
             patch.object(control, 'run', return_value=json.dumps(dict(surfaces=1))) as run:
            with self.assertRaisesRegex(ValueError, 'older renderer'):
                control.disable(Path('/test/build'))
        self.assertEqual(run.call_count, 1)

    def test_disable_preserves_module_when_retirement_is_rejected(self):
        with patch.object(control, 'loaded', return_value=True), \
             patch.object(control, 'run', side_effect=[json.dumps(dict(retiring=False, surfaces=0, managers=0)), 'rejected']) as run:
            with self.assertRaisesRegex(ValueError, 'retirement failed'):
                control.disable(Path('/test/build'))
        self.assertEqual(run.call_count, 2)

    def test_loaded_refuses_unknown_state_and_accepts_valid_lists(self):
        for response in ('not-json', '{"error":"no list"}', '[null]'):
            with self.subTest(response=response), patch.object(control, 'run', return_value=response):
                with self.assertRaises(ValueError):
                    control.loaded(Path('/test/build'))
        with patch.object(control, 'run', side_effect=subprocess.CalledProcessError(1, 'hyprctl')):
            with self.assertRaises(subprocess.CalledProcessError):
                control.loaded(Path('/test/build'))
        for plugins, expected in [([], False), ([{'name': 'native-material'}], True)]:
            with patch.object(control, 'run', return_value=json.dumps(plugins)):
                self.assertEqual(control.loaded(Path('/test/build')), expected)



class GtkGlassOptInTests(unittest.TestCase):
    def setUp(self):
        import native_material_client
        self.client = native_material_client
        self.client._library = None

    def test_ordinary_launch_never_loads_native_library(self):
        with patch.dict(self.client.os.environ, {}, clear=True), patch.object(self.client.ctypes, "CDLL") as load:
            self.assertFalse(self.client.attach(object()))
            load.assert_not_called()

    def test_session_following_requires_active_renderer_and_respects_opt_out(self):
        with patch.dict(self.client.os.environ, {'HYPRLAND_INSTANCE_SIGNATURE': 'fixture'}, clear=True), \
                patch.object(self.client, 'session_active', return_value=False) as active, \
                patch.object(self.client.ctypes, 'CDLL') as load:
            self.assertFalse(self.client.attach(object(), follow_session=True))
            active.assert_called_once_with()
            load.assert_not_called()
            active.reset_mock()
            with patch.dict(self.client.os.environ, {'KANSO_NATIVE_GLASS': '0'}):
                self.assertFalse(self.client.attach(object(), follow_session=True))
            active.assert_not_called()

    def test_session_detection_refuses_missing_retired_and_malformed_renderers(self):
        with patch.dict(self.client.os.environ, {}, clear=True), \
                patch.object(self.client.subprocess, 'run') as run:
            self.assertFalse(self.client.session_active())
            run.assert_not_called()
        with patch.dict(self.client.os.environ, {'HYPRLAND_INSTANCE_SIGNATURE': 'fixture'}, clear=True), \
                patch.object(self.client.subprocess, 'run') as run:
            for state in ({'protocol': 4, 'retiring': False}, {'protocol': 4, 'retiring': True},
                          {'protocol': 1, 'retiring': False}, {}, [], None):
                with self.subTest(state=state):
                    run.return_value.stdout = json.dumps(state)
                    self.assertEqual(self.client.session_active(), state == {'protocol': 4, 'retiring': False})
            run.return_value.stdout = 'unknown request'
            self.assertFalse(self.client.session_active())
            run.side_effect = self.client.subprocess.TimeoutExpired('hyprctl', 1)
            self.assertFalse(self.client.session_active())

    def test_verified_client_follows_session_without_launch_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'libnative-material-client.so'
            path.write_bytes(b'fixture')
            (Path(tmp) / 'build.json').write_text(json.dumps({'files': {path.name: control.sha(path)}}))
            with patch.dict(self.client.os.environ, {'HOME': tmp, 'KANSO_NATIVE_GLASS_BUILD': tmp}, clear=True), \
                    patch.object(self.client, 'session_active', return_value=True), \
                    patch.object(self.client.ctypes, 'CDLL') as load, \
                    patch.object(self.client.ctypes.pythonapi, 'PyCapsule_GetPointer', return_value=1234):
                load.return_value.native_glass_attach.return_value = 1
                self.assertTrue(self.client.attach(SimpleNamespace(__gpointer__=object()), follow_session=True))
                load.return_value.native_glass_attach.assert_called_once_with(1234, 24, 18, 5, 65)

    def test_missing_or_modified_client_uses_existing_style(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"KANSO_NATIVE_GLASS": "1", "KANSO_NATIVE_GLASS_BUILD": tmp}
            with patch.dict(self.client.os.environ, env), patch.object(self.client.ctypes, "CDLL") as load:
                self.assertFalse(self.client.attach(object()))
                path = Path(tmp) / "libnative-material-client.so"
                path.write_bytes(b"changed")
                (Path(tmp) / "build.json").write_text(json.dumps({"files": {path.name: "wrong"}}))
                self.assertFalse(self.client.attach(object()))
                load.assert_not_called()
                for document in ([], None, {"files": []}):
                    (Path(tmp) / "build.json").write_text(json.dumps(document))
                    self.assertFalse(self.client.attach(object()))
                load.assert_not_called()

    def test_verified_client_attaches_only_after_explicit_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "libnative-material-client.so"; path.write_bytes(b"fixture")
            (Path(tmp) / "build.json").write_text(json.dumps({"files": {path.name: control.sha(path)}}))
            with patch.dict(self.client.os.environ, {"KANSO_NATIVE_GLASS": "1", "KANSO_NATIVE_GLASS_BUILD": tmp}), \
                    patch.object(self.client.ctypes, "CDLL") as load, \
                    patch.object(self.client.ctypes.pythonapi, "PyCapsule_GetPointer", return_value=1234):
                load.return_value.native_glass_attach.return_value = 1
                self.assertTrue(self.client.attach(SimpleNamespace(__gpointer__=object())))
                load.return_value.native_glass_attach.assert_called_once_with(1234, 24, 18, 5, 65)
                load.return_value.native_glass_foreground.assert_not_called()
                load.return_value.native_glass_prepare.assert_not_called()
                load.return_value.native_glass_motion.assert_not_called()

    def test_ink_requires_separate_opt_in_and_keeps_material_with_older_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "libnative-material-client.so"; path.write_bytes(b"fixture")
            (Path(tmp) / "build.json").write_text(json.dumps({"files": {path.name: control.sha(path)}}))
            with patch.dict(self.client.os.environ, {"KANSO_NATIVE_GLASS": "1", "KANSO_NATIVE_GLASS_BUILD": tmp}), \
                    patch.object(self.client.ctypes, "CDLL") as load, \
                    patch.object(self.client.ctypes.pythonapi, "PyCapsule_GetPointer", return_value=1234):
                library = load.return_value
                library.native_glass_attach.return_value = 1
                # A version 2 compositor declines ink while keeping the lens.
                library.native_glass_foreground.return_value = 0
                window = SimpleNamespace(__gpointer__=object())
                self.assertTrue(self.client.attach(window, adaptive_ink=True))
                library.native_glass_foreground.assert_called_once_with(1234, 1)
                # An older receipt-verified library may not export the new API.
                del library.native_glass_foreground
                self.assertTrue(self.client.attach(window, adaptive_ink=True))

    def test_preparation_is_explicit_and_optional_for_older_libraries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "libnative-material-client.so"; path.write_bytes(b"fixture")
            (Path(tmp) / "build.json").write_text(json.dumps({"files": {path.name: control.sha(path)}}))
            with patch.dict(self.client.os.environ, {"KANSO_NATIVE_GLASS": "1", "KANSO_NATIVE_GLASS_BUILD": tmp}), \
                    patch.object(self.client.ctypes, "CDLL") as load, \
                    patch.object(self.client.ctypes.pythonapi, "PyCapsule_GetPointer", return_value=1234):
                library = load.return_value
                library.native_glass_attach.return_value = 1
                window = SimpleNamespace(__gpointer__=object())
                self.assertTrue(self.client.attach(window, prepare=True))
                library.native_glass_prepare.assert_called_once_with(1234, 1)
                library.native_glass_foreground.assert_not_called()
                del library.native_glass_prepare
                self.assertTrue(self.client.attach(window, prepare=True))

    def test_motion_is_explicit_and_optional_for_older_libraries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "libnative-material-client.so"; path.write_bytes(b"fixture")
            (Path(tmp) / "build.json").write_text(json.dumps({"files": {path.name: control.sha(path)}}))
            with patch.dict(self.client.os.environ, {"KANSO_NATIVE_GLASS": "1", "KANSO_NATIVE_GLASS_BUILD": tmp}), \
                    patch.object(self.client.ctypes, "CDLL") as load, \
                    patch.object(self.client.ctypes.pythonapi, "PyCapsule_GetPointer", return_value=1234):
                library = load.return_value
                library.native_glass_attach.return_value = 1
                library.native_glass_motion.return_value = 0
                window = SimpleNamespace(__gpointer__=object())
                self.assertTrue(self.client.attach(window, motion=True))
                library.native_glass_motion.assert_called_once_with(1234, 1)
                library.native_glass_prepare.assert_not_called()
                library.native_glass_foreground.assert_not_called()
                del library.native_glass_motion
                self.assertTrue(self.client.attach(window, motion=True))


if __name__ == "__main__":
    unittest.main()
