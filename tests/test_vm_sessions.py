"""Real local processes test session ownership without creating another VM."""
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

VM = Path(__file__).resolve().parents[1] / 'scripts/vm'
sys.path.insert(0, str(VM))
import sessions
import deployment


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lab = Path(self.tmp.name) / 'lab'; self.lab.mkdir()
        self.owner = Path(self.tmp.name) / 'feature-a'
        self.other = Path(self.tmp.name) / 'feature-b'
        self.addCleanup(self.finish)

    def finish(self):
        state = sessions.status(self.lab)
        if state['state'] == 'owned':
            sessions.release(self.lab, state['checkout'])

    def claim(self):
        return sessions.claim(self.lab, self.owner, 'feature A')

    def child(self, code):
        return subprocess.run([sys.executable, '-c', code], env={**os.environ, 'PYTHONPATH': str(VM)}, capture_output=True, text=True, timeout=10)

    def test_owner_survives_command_exit_and_excludes_new_and_old_clients(self):
        state = self.claim()
        for i in range(2):
            with sessions.operation(self.lab, self.owner, 'step ' + str(i)):
                self.assertEqual(sessions.status(self.lab)['id'], state['id'])
        self.assertIsNone(sessions.status(self.lab)['active'])
        with self.assertRaisesRegex(RuntimeError, 'belongs to'):
            with sessions.operation(self.lab, self.other, 'competitor'):
                self.fail('Foreign owner entered')
        legacy = self.child(f"import fcntl\nf=open({str(self.lab/'agent.lock')!r},'a+')\nfcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)")
        self.assertNotEqual(legacy.returncode, 0)
        self.assertIn('BlockingIOError', legacy.stderr)
        self.assertEqual(sessions.claim(self.lab, self.owner, 'same feature')['id'], state['id'])

    def test_active_operation_serializes_and_cannot_be_released(self):
        state = self.claim()
        with sessions.operation(self.lab, self.owner, 'native input'):
            self.assertEqual(sessions.status(self.lab)['active']['pid'], os.getpid())
            with self.assertRaisesRegex(RuntimeError, 'Lab busy'):
                with sessions.operation(self.lab, self.owner, 'overlap'): pass
            with self.assertRaisesRegex(RuntimeError, 'active operation'):
                sessions.release(self.lab, self.other, state['id'], 'Explicit idle handoff')
        with self.assertRaisesRegex(RuntimeError, '--id and --reason'):
            sessions.release(self.lab, self.other)
        with self.assertRaisesRegex(RuntimeError, 'identity changed'):
            sessions.release(self.lab, self.other, 'old-identity', 'stale request')
        sessions.release(self.lab, self.other, state['id'], 'Finished with feature A')
        self.assertEqual(sessions.status(self.lab)['state'], 'free')

    def test_dead_operation_releases_only_operation_not_session(self):
        state = self.claim()
        code = f"import sessions,time\nwith sessions.operation({str(self.lab)!r},{str(self.owner)!r},'child'):\n print('entered',flush=True)\n time.sleep(60)"
        process = subprocess.Popen([sys.executable, '-c', code], env={**os.environ, 'PYTHONPATH': str(VM)}, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(process.stdout.readline().strip(), 'entered')
            process.kill(); process.wait(timeout=5)
            deadline = time.monotonic() + 3
            while sessions.status(self.lab)['active'] is not None and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertIsNone(sessions.status(self.lab)['active'])
            self.assertEqual(sessions.status(self.lab)['id'], state['id'])
            with sessions.operation(self.lab, self.owner, 'recovered operation'): pass
        finally:
            if process.poll() is None: process.kill(); process.wait(timeout=5)
            process.stdout.close()

    def test_crashed_guardian_requires_exact_stale_identity_and_reason(self):
        state = self.claim()
        os.kill(state['pid'], signal.SIGKILL)
        deadline = time.monotonic() + 3
        while sessions.status(self.lab)['state'] != 'stale' and time.monotonic() < deadline:
            time.sleep(.01)
        with self.assertRaisesRegex(RuntimeError, 'No automatic takeover'):
            sessions.claim(self.lab, self.other, 'feature B')
        with self.assertRaisesRegex(RuntimeError, 'No automatic takeover'):
            sessions.claim(self.lab, self.other, 'feature B', recover='wrong', reason='not the right owner')
        next_owner = sessions.claim(self.lab, self.other, 'feature B', recover=state['id'], reason='Owner crashed; evidence retained')
        self.assertNotEqual(next_owner['id'], state['id'])
        self.assertEqual(json.loads((self.lab/'sessions'/(state['id']+'.json')).read_text())['state'], 'abandoned')

    def test_legacy_operation_blocks_session_claim(self):
        with (self.lab/'agent.lock').open('a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(sessions.status(self.lab)['state'], 'legacy_busy')
            with self.assertRaisesRegex(RuntimeError, 'Lab busy'):
                self.claim()

    def test_read_only_observer_is_serialized_without_taking_ownership(self):
        state = self.claim()
        with sessions.operation(self.lab, self.other, 'doctor', observer=True):
            self.assertEqual(sessions.status(self.lab)['checkout'], str(self.owner))
        self.assertEqual(sessions.status(self.lab)['id'], state['id'])

    def test_cli_ownership_persists_across_separate_invocations(self):
        env = {**os.environ, 'DOTFILES_VM_DIR': str(self.lab)}
        def cli(*args):
            result = subprocess.run([sys.executable, str(VM/'agent.py'), '--json', 'session', *args], env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            return json.loads(result.stdout)['data']
        state = cli('claim', '--name', 'multi-command proof')
        self.assertEqual(cli('status')['id'], state['id'])
        self.assertEqual(cli('release')['state'], 'released')
        self.assertEqual(cli('status')['state'], 'free')

    def test_foreign_cli_exec_is_refused_before_guest_or_profile_access(self):
        self.claim()
        (self.lab/'.dotfiles-desktop-lab').write_text('dotfiles-desktop-lab-v1\n')
        result = subprocess.run([sys.executable, str(VM/'agent.py'), '--json', 'exec', 'printf must-not-run'],
            env={**os.environ, 'DOTFILES_VM_DIR': str(self.lab)}, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        response = json.loads(result.stdout)
        self.assertIn('belongs to', response['error'])
        self.assertIsNone(response['evidence'])
        self.assertIsNone(response['data'])

    def test_clean_same_feature_reuse_keeps_incremental_deployment(self):
        self.claim()
        deployment.record_deploy(self.lab, self.owner, {'scopes': [], 'files': {}, 'sha256': 'complete'})
        sessions.release(self.lab, self.owner)
        self.claim()
        deployment.before_deploy(self.lab, self.owner, ['scripts'], 'healthy')
        self.assertFalse(deployment.read(self.lab).get('requires_reset', False))

    def test_guardian_loss_during_operation_invalidates_provenance(self):
        state = self.claim()
        deployment.record_deploy(self.lab, self.owner, {'scopes': [], 'files': {}, 'sha256': 'complete'})
        with self.assertRaisesRegex(RuntimeError, 'guardian was lost'):
            with sessions.operation(self.lab, self.owner, 'guest mutation'):
                os.kill(state['pid'], signal.SIGKILL)
                deadline = time.monotonic() + 3
                while sessions.status(self.lab)['state'] != 'unresponsive' and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertEqual(sessions.status(self.lab)['state'], 'unresponsive')
                with self.assertRaisesRegex(RuntimeError, 'Lab busy'):
                    sessions.claim(self.lab, self.other, 'cannot enter mid-operation')
        self.assertEqual(sessions.status(self.lab)['state'], 'stale')
        sessions.claim(self.lab, self.owner, 'recovered', recover=state['id'], reason='Interrupted operation preserved')
        with self.assertRaisesRegex(RuntimeError, 'provenance is unknown'):
            deployment.before_deploy(self.lab, self.owner, [], 'healthy')


class DeploymentTests(unittest.TestCase):
    def test_switch_requires_baseline_and_complete_source_before_scoped_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab = Path(tmp); a = lab/'a'; b = lab/'b'
            with self.assertRaisesRegex(RuntimeError, 'no checkout provenance'):
                deployment.before_deploy(lab, a, [], 'healthy')
            deployment.record_reset(lab, 'healthy')
            with self.assertRaisesRegex(RuntimeError, 'complete source'):
                deployment.before_deploy(lab, a, ['scripts'], 'healthy')
            deployment.before_deploy(lab, a, [], 'healthy')
            deployment.record_deploy(lab, a, {'scopes': [], 'files': {'scripts/a.py': {'sha256': 'a'}, 'settings/preferences.json': {'sha256': 'preferences'}}, 'sha256': 'first'})
            deployment.before_deploy(lab, a, ['scripts'], 'healthy')
            deployment.record_deploy(lab, a, {'scopes': ['scripts'], 'files': {'scripts/b.py': {'sha256': 'b'}}, 'sha256': 'second'})
            self.assertEqual(set(deployment.read(lab)['files']), {'scripts/b.py', 'settings/preferences.json'})
            for scopes in ([], ['scripts']):
                with self.assertRaisesRegex(RuntimeError, 'another checkout'):
                    deployment.before_deploy(lab, b, scopes, 'healthy')
            deployment.record_reset(lab, 'healthy')
            deployment.before_deploy(lab, b, [], 'healthy')

    def test_initial_provisioning_without_baseline_still_requires_full_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            deployment.before_deploy(tmp, tmp, [], None)
            with self.assertRaisesRegex(RuntimeError, 'complete source'):
                deployment.before_deploy(tmp, tmp, ['scripts'], None)

class ProvenanceFailureTests(unittest.TestCase):
    def test_interrupted_deployment_blocks_tests_and_scoped_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab = Path(tmp); checkout = lab/'checkout'
            deployment.record_deploy(lab, checkout, {'scopes': [], 'files': {}, 'sha256': 'old'})
            deployment.begin_deploy(lab, checkout)
            with self.assertRaisesRegex(RuntimeError, 'complete deployment'):
                deployment.require_checkout(lab, checkout)
            with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                deployment.before_deploy(lab, checkout, ['scripts'], 'healthy')
            deployment.before_deploy(lab, checkout, [], 'healthy')
            deployment.record_deploy(lab, checkout, {'scopes': [], 'files': {}, 'sha256': 'new'})
            deployment.require_checkout(lab, checkout)

    def test_old_client_between_sessions_invalidates_source_without_touching_guest(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab = Path(tmp); checkout = lab/'checkout'
            first = sessions.claim(lab, checkout, 'first')
            sessions.release(lab, checkout)
            deployment.record_deploy(lab, checkout, {'scopes': [], 'files': {}, 'sha256': 'first'})
            # Exactly the old client's final lock-file cleanup, under the OS lock.
            with (lab/'agent.lock').open('r+') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                lock.truncate()
            second = sessions.claim(lab, checkout, 'second')
            try:
                self.assertNotEqual(first['id'], second['id'])
                with self.assertRaisesRegex(RuntimeError, 'provenance is unknown'):
                    deployment.before_deploy(lab, checkout, [], 'healthy')
            finally:
                sessions.release(lab, checkout)
