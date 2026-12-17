"""Tests for RAM-gated CoW VM pool, idle auto-yield, fast live switching, and baseline freshness."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
VM = ROOT / 'scripts/vm'
sys.path.insert(0, str(VM))
sys.path.insert(0, str(ROOT / 'scripts'))

import agent
import deployment
import desktop_branch
import freshness
import lab
import pool
import sessions


def _fake_tools(*args, golden_dir=None, golden_rw=False, **kwargs):
    """Simulate qemu-img info/rebase/create/check/commit/convert on local files without Docker."""
    if args[:2] == ('qemu-img', 'info'):
        target_arg = args[-1]
        if target_arg.startswith('/golden/') and golden_dir is not None:
            img = Path(golden_dir) / target_arg.removeprefix('/golden/')
        else:
            img = Path(target_arg.replace('/lab/', str(lab.LAB) + '/'))
        payload = {}
        if img.is_file():
            try:
                data = json.loads(img.read_text())
                if 'backing' in data:
                    payload['backing-filename'] = data['backing']
            except (UnicodeDecodeError, ValueError):
                pass
        return subprocess.CompletedProcess(list(args), 0, json.dumps(payload).encode(), b'')
    if args[:2] == ('qemu-img', 'rebase'):
        assert golden_rw, 'qemu-img rebase must mount /golden read-write'
        new_backing = args[args.index('-b') + 1]
        target_arg = args[-1]
        img = Path(golden_dir) / target_arg.removeprefix('/golden/')
        img.write_text(json.dumps({'backing': new_backing}))
        return subprocess.CompletedProcess(list(args), 0, b'', b'')
    if args[:2] == ('qemu-img', 'create'):
        target = Path(args[-1].replace('/lab/', str(lab.LAB) + '/'))
        backing = args[args.index('-b') + 1]
        target.write_text(json.dumps({'overlay_of': backing}))
    elif args[:2] == ('qemu-img', 'convert'):
        dest = args[-1]
        if dest.startswith('/golden/'):
            target = Path(golden_dir) / dest.removeprefix('/golden/')
        else:
            target = Path(dest.replace('/lab/', str(lab.LAB) + '/'))
        target.write_bytes(b'flattened-qcow2-data')
    elif args[:2] == ('qemu-img', 'commit'):
        assert golden_rw, 'qemu-img commit must mount /golden read-write'
    return subprocess.CompletedProcess(list(args), 0, b'', b'')


class PoolLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'vm-root'
        self.root.mkdir()
        self.feat_a = Path(self.tmp.name) / 'feat-a'
        self.feat_b = Path(self.tmp.name) / 'feat-b'
        self.feat_c = Path(self.tmp.name) / 'feat-c'
        for p in (self.feat_a, self.feat_b, self.feat_c):
            p.mkdir()
        self._seed_legacy_lab()
        self.addCleanup(self._release_all)

    def _seed_legacy_lab(self):
        (self.root / lab.MARKER).write_text('dotfiles-desktop-lab-v1\n')
        (self.root / 'desktop.qcow2').write_bytes(b'base-golden-disk')
        (self.root / 'OVMF_VARS.fd').write_bytes(b'uefi-vars')
        (self.root / 'checkpoint-healthy.fd').write_bytes(b'healthy-uefi-vars')
        (self.root / 'id_ed25519').write_text('private-key')
        (self.root / 'id_ed25519.pub').write_text('public-key')
        (self.root / 'seed.iso').write_bytes(b'seed-iso')
        profile = {
            'schema': 1,
            'lab': str(self.root),
            'container': 'legacy-lab',
            'port': 22222,
            'graphics': 'gl',
            'memory_mb': 4096,
            'cpus': 4,
            'tools_image': 'sha256:tools',
            'base_sha256': lab.BASE_SHA256,
            'baseline': 'healthy',
        }
        (self.root / 'profile.json').write_text(json.dumps(profile, indent=2) + '\n')
        ckpt = {
            'schema': 1,
            'role': 'healthy-baseline',
            'profile': profile,
            'host_source_sha256': 'abc123',
            'time': time.time(),
        }
        (self.root / 'checkpoint-healthy.json').write_text(json.dumps(ckpt, indent=2) + '\n')

    def _release_all(self):
        if not pool.is_pool(self.root):
            st = sessions.status(self.root)
            if st['state'] == 'owned':
                sessions.release(self.root, st['checkout'])
            return
        state = pool.read_pool(self.root)
        for info in list(state['slots'].values()):
            sdir = Path(info['dir'])
            if sdir.exists():
                st = sessions.status(sdir)
                if st['state'] == 'owned':
                    sessions.release(sdir, st['checkout'])

    def _init_pool(self, policy=None):
        with patch.object(lab, 'container_state', return_value=None), \
             patch.object(lab, 'checkpoint'), \
             patch.object(lab, 'tools', side_effect=_fake_tools):
            return pool.init_pool(self.root, policy=policy)

    def test_pool_init_freezes_golden_readonly_and_creates_cow_slot0(self):
        status = self._init_pool()
        self.assertTrue(status['pool'])
        golden_img = self.root / 'golden/healthy.qcow2'
        golden_vars = self.root / 'golden/healthy.fd'
        self.assertTrue(golden_img.is_file())
        self.assertFalse((self.root / 'desktop.qcow2').exists())
        self.assertEqual(stat.S_IMODE(golden_img.stat().st_mode), 0o444)
        self.assertEqual(stat.S_IMODE(golden_vars.stat().st_mode), 0o444)
        slot0 = self.root / 'slots/slot-0'
        overlay_meta = json.loads((slot0 / 'desktop.qcow2').read_text())
        self.assertEqual(overlay_meta['overlay_of'], '/golden/healthy.qcow2')

    def test_pool_init_relocates_lab_backing_chain_into_golden_and_heals_empty_slots(self):
        base_name = 'Arch-Linux-x86_64-cloudimg-20261001.604814.qcow2'
        (self.root / base_name).write_bytes(b'cloud-base-image')
        (self.root / 'desktop.qcow2').write_text(json.dumps({'backing': f'/lab/{base_name}'}))

        status = self._init_pool()
        self.assertEqual(len(status['slots']), 1)
        golden_base = self.root / 'golden' / base_name
        golden_img = self.root / 'golden/healthy.qcow2'
        self.assertTrue(golden_base.is_file())
        self.assertEqual(stat.S_IMODE(golden_base.stat().st_mode), 0o444)
        self.assertEqual(stat.S_IMODE(golden_img.stat().st_mode), 0o444)
        self.assertEqual(json.loads(golden_img.read_text())['backing'], f'/golden/{base_name}')

        # Simulate a partial previous init (current.json exists, slots empty, backing still /lab/...)
        golden_img.chmod(0o644)
        golden_img.write_text(json.dumps({'backing': f'/lab/{base_name}'}))
        golden_img.chmod(0o444)
        golden_base.chmod(0o644)
        golden_base.unlink()
        with patch.object(lab, 'container_state', return_value=None):
            pool.destroy_slot(self.root, 'slot-0')
        self.assertEqual(pool.read_pool(self.root)['slots'], {})

        healed = self._init_pool()
        self.assertEqual(len(healed['slots']), 1)
        self.assertEqual(healed['slots'][0]['id'], 'slot-0')
        self.assertTrue(golden_base.is_file())
        self.assertEqual(json.loads(golden_img.read_text())['backing'], f'/golden/{base_name}')

    def test_pool_init_refuses_while_root_session_owned(self):
        sessions.claim(self.root, self.feat_a, 'active-agent')
        with self.assertRaisesRegex(RuntimeError, 'owned'):
            pool.init_pool(self.root)

    def test_ram_gate_spawns_parallel_slot_and_reaps_ephemeral_on_release(self):
        self._init_pool()
        plenty_ram = {'total_mb': 16384, 'available_mb': 10000, 'free_mb': 5000}
        plenty_disk = {'total_gb': 140.0, 'free_gb': 12.0}
        with patch.object(pool, 'host_memory', return_value=plenty_ram), \
             patch.object(pool, 'host_disk', return_value=plenty_disk), \
             patch.object(pool, '_container_running', return_value=False), \
             patch.object(pool, '_stop_slot_container'), \
             patch.object(lab, 'tools', side_effect=_fake_tools):
            claim_a = pool.claim_slot(self.root, self.feat_a, 'feature-a')
            self.assertEqual(claim_a['slot'], 'slot-0')
            self.assertFalse(claim_a['ephemeral'])

            claim_b = pool.claim_slot(self.root, self.feat_b, 'feature-b')
            self.assertEqual(claim_b['slot'], 'slot-1')
            self.assertTrue(claim_b['ephemeral'])
            self.assertTrue(claim_b['spawned'])
            self.assertEqual(claim_b['port'], 22223)

            # Transparent per-checkout routing
            dir_a, info_a, gdir_a = pool.resolve_lab(self.root, self.feat_a)
            dir_b, info_b, gdir_b = pool.resolve_lab(self.root, self.feat_b)
            self.assertEqual(info_a['id'], 'slot-0')
            self.assertEqual(info_b['id'], 'slot-1')
            self.assertEqual(dir_a, (self.root / 'slots/slot-0').resolve())
            self.assertEqual(dir_b, (self.root / 'slots/slot-1').resolve())
            self.assertEqual(gdir_a, (self.root / 'golden').resolve())
            self.assertEqual(gdir_b, gdir_a)

            # Releasing ephemeral slot stops & deletes its CoW directory immediately.
            rel_b = pool.release_slot(self.root, self.feat_b)
            self.assertTrue(rel_b['reaped'])
            self.assertFalse((self.root / 'slots/slot-1').exists())
            self.assertNotIn('slot-1', pool.read_pool(self.root)['slots'])

    def test_ram_gate_denies_spawn_when_headroom_too_low(self):
        self._init_pool()
        tight_ram = {'total_mb': 16384, 'available_mb': 5000, 'free_mb': 1500}
        plenty_disk = {'total_gb': 140.0, 'free_gb': 10.0}
        with patch.object(pool, 'host_memory', return_value=tight_ram), \
             patch.object(pool, 'host_disk', return_value=plenty_disk), \
             patch.object(pool, '_container_running', return_value=False):
            pool.claim_slot(self.root, self.feat_a, 'feature-a')
            with self.assertRaisesRegex(RuntimeError, 'insufficient host RAM headroom.*--wait'):
                pool.claim_slot(self.root, self.feat_b, 'feature-b')

    def test_maintenance_quiescent_auto_stops_free_warm_slot_but_refuses_owned(self):
        self._init_pool()
        with patch.object(pool, '_container_running', return_value=True), \
             patch.object(pool, '_stop_slot_container') as stop_mock:
            stopped = pool.require_maintenance_quiescent(self.root, stop_free=True)
            self.assertEqual(stopped, ['slot-0'])
            stop_mock.assert_called_once()
        pool.claim_slot(self.root, self.feat_a, 'active-owner')
        with patch.object(pool, '_container_running', return_value=True), \
             patch.object(pool, '_stop_slot_container') as stop_mock:
            with self.assertRaisesRegex(RuntimeError, 'active-owner'):
                pool.require_maintenance_quiescent(self.root, stop_free=True)
            stop_mock.assert_not_called()

    def test_fifo_wait_queue_acquires_slot_on_release_and_prunes_dead_waiters(self):
        self._init_pool()
        tight_ram = {'total_mb': 16384, 'available_mb': 4000, 'free_mb': 1000}
        plenty_disk = {'total_gb': 140.0, 'free_gb': 10.0}

        # Inject a dead waiter PID ahead in the queue to prove automatic dead-PID pruning.
        state = pool.read_pool(self.root)
        state['queue'].append({'ticket': 'dead-ticket', 'checkout': '/tmp/dead', 'name': 'dead', 'pid': 99999999, 'since': time.time() - 60})
        pool.write_pool(self.root, state)

        with patch.object(pool, 'host_memory', return_value=tight_ram), \
             patch.object(pool, 'host_disk', return_value=plenty_disk), \
             patch.object(pool, '_container_running', return_value=False):
            pool.claim_slot(self.root, self.feat_a, 'feature-a')

            def release_soon():
                time.sleep(0.25)
                pool.release_slot(self.root, self.feat_a)

            worker = threading.Thread(target=release_soon)
            worker.start()
            try:
                claim_b = pool.claim_slot(self.root, self.feat_b, 'feature-b', wait_timeout=5.0, poll_interval=0.05)
            finally:
                worker.join(timeout=5)
            self.assertEqual(claim_b['slot'], 'slot-0')
            self.assertEqual(claim_b['checkout'], str(self.feat_b.resolve()))
            self.assertEqual(pool.read_pool(self.root)['queue'], [])

    def test_idle_auto_yield_respects_active_operations_and_pin(self):
        self._init_pool(policy={'idle_yield_seconds': 0.1})
        tight_ram = {'total_mb': 16384, 'available_mb': 4000, 'free_mb': 1000}
        plenty_disk = {'total_gb': 140.0, 'free_gb': 10.0}
        slot0 = self.root / 'slots/slot-0'

        with patch.object(pool, 'host_memory', return_value=tight_ram), \
             patch.object(pool, 'host_disk', return_value=plenty_disk), \
             patch.object(pool, '_container_running', return_value=False):
            # 1. Pinned session must NOT be auto-yielded even when idle.
            pool.claim_slot(self.root, self.feat_a, 'pinned-a', yieldable=False)
            time.sleep(0.15)
            with self.assertRaisesRegex(RuntimeError, 'No VM pool slot available'):
                pool.claim_slot(self.root, self.feat_b, 'feature-b')
            pool.release_slot(self.root, self.feat_a)

            # 2. Active operation must NOT be auto-yielded even when unpinned.
            claim_a = pool.claim_slot(self.root, self.feat_a, 'active-a', yieldable=True)
            with sessions.operation(slot0, self.feat_a, 'running-check'):
                time.sleep(0.15)
                with self.assertRaisesRegex(RuntimeError, 'No VM pool slot available'):
                    pool.claim_slot(self.root, self.feat_b, 'feature-b')

            # 3. Once idle past idle_yield_seconds, slot yields cleanly to waiting checkout.
            time.sleep(0.15)
            claim_b = pool.claim_slot(self.root, self.feat_b, 'feature-b')
            self.assertEqual(claim_b['slot'], 'slot-0')
            self.assertTrue(claim_b['yielded_previous'])
            archived = json.loads((slot0 / 'sessions' / f"{claim_a['id']}.json").read_text())
            self.assertEqual(archived['state'], 'yielded')
            self.assertEqual(archived['yielded_to']['checkout'], str(self.feat_b.resolve()))

    def test_qemu_start_uses_readonly_golden_mount_balloon_and_discard(self):
        self._init_pool()
        slot0 = self.root / 'slots/slot-0'
        (slot0 / 'qmp.sock').touch()
        (slot0 / 'vnc.sock').touch()
        previous = (lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE)
        try:
            lab.set_lab(slot0, root=self.root, golden_dir=self.root / 'golden', port=22222)
            orig_stat = Path.stat

            def fake_stat(path_self, *args, **kwargs):
                if str(path_self) in {'/dev/dri/renderD128', '/dev/kvm'}:
                    return type('Stat', (), {'st_gid': 44})()
                return orig_stat(path_self, *args, **kwargs)

            with patch.object(lab.os, 'access', return_value=True), \
                 patch.object(lab.Path, 'stat', autospec=True, side_effect=fake_stat), \
                 patch.object(lab, 'container_state', return_value=None), \
                 patch.object(lab, 'run') as docker_run:
                # Re-create dummy sockets when start() unlinks them and loops waiting.
                def fake_run(cmd, **kwargs):
                    (slot0 / 'qmp.sock').touch()
                    (slot0 / 'vnc.sock').touch()
                    return subprocess.CompletedProcess(cmd, 0, b'', b'')
                docker_run.side_effect = fake_run
                lab.start()
                args = docker_run.call_args.args[0]
                self.assertIn(f"{(self.root / 'golden').resolve()}:/golden:ro", args)
                self.assertIn('file=/lab/desktop.qcow2,if=virtio,format=qcow2,discard=unmap', args)
                self.assertIn('virtio-balloon,free-page-reporting=on', args)
        finally:
            lab.LAB, lab.ROOT_LAB, lab.GOLDEN_DIR, lab.CONTAINER, lab.PORT, lab.IMAGE = previous


class FastLiveSwitchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.lab_dir = self.root / 'lab'
        self.lab_dir.mkdir()
        (self.lab_dir / lab.MARKER).write_text('dotfiles-desktop-lab-v1\n')
        self.feat_a = self.root / 'feat-a'
        self.feat_b = self.root / 'feat-b'
        self.feat_a.mkdir()
        self.feat_b.mkdir()
        cfg = {
            'schema': 1,
            'lab': str(self.lab_dir),
            'container': 'test-switch',
            'port': 22222,
            'graphics': 'gl',
            'memory_mb': 2560,
            'cpus': 3,
            'tools_image': 'sha256:fixed',
            'base_sha256': lab.BASE_SHA256,
            'baseline': 'healthy',
        }
        (self.lab_dir / 'profile.json').write_text(json.dumps(cfg))
        for name, value in [('LAB', self.lab_dir), ('REPO', self.feat_b), ('GOLDEN_DIR', None)]:
            ctx = patch.object(lab, name, value)
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_live_switch_succeeds_for_clean_userspace_branch_change(self):
        snap_a = {'sha256': 'aaa', 'scopes': [], 'files': {'scripts/a.py': {'sha256': '1'}, 'settings/preferences.json': {'sha256': 'p'}}}
        snap_b = {'sha256': 'bbb', 'scopes': [], 'files': {'scripts/b.py': {'sha256': '2'}, 'settings/preferences.json': {'sha256': 'p'}}}
        deployment.record_deploy(self.lab_dir, self.feat_a, snap_a)

        def fake_deploy(**kwargs):
            self.assertTrue(kwargs.get('allow_switch'))
            deployment.record_deploy(self.lab_dir, self.feat_b, kwargs['snapshot'])
            return kwargs['snapshot']

        with patch.object(agent, 'ready', return_value={'healthy': True}), \
             patch.object(agent, 'health', return_value={'healthy': True}), \
             patch.object(agent, 'probe', return_value='') as probe, \
             patch.object(lab, 'source_manifest', return_value=snap_b), \
             patch.object(lab, 'inspect_source', return_value={'changed': ['scripts/b.py'], 'removed': ['scripts/a.py'], 'stow_changes': []}) as inspect_src, \
             patch.object(lab, 'deploy', side_effect=fake_deploy), \
             patch.object(agent, 'activate_source', return_value={'restarted': ['kanso-shell']}) as activate:
            result = agent.ready_source(reset_first=False, allow_switch=True)

        self.assertTrue(result['source_sync']['switched_checkout'])
        self.assertEqual(inspect_src.call_args.args[0]['preserve'], [])
        activate.assert_called_once_with(None)
        self.assertTrue(any('settings_driver.py' in call.args[0] for call in probe.call_args_list))
        self.assertEqual(deployment.read(self.lab_dir)['checkout'], str(self.feat_b.resolve()))

    def test_live_switch_refuses_when_system_dirty(self):
        snap_a = {'sha256': 'aaa', 'scopes': [], 'files': {'scripts/a.py': {'sha256': '1'}}}
        deployment.record_deploy(self.lab_dir, self.feat_a, snap_a)
        deployment.mark_system_dirty(self.lab_dir, 'check smoke')
        with patch.object(agent, 'ready') as ready:
            with self.assertRaisesRegex(RuntimeError, 'system-level mutations.*check smoke'):
                agent.ready_source(reset_first=False, allow_switch=True)
            ready.assert_not_called()

    def test_sync_retries_transient_runtime_generated_archive_race_only(self):
        snap = {'sha256': 'abc123456789', 'scopes': [], 'files': {'settings/preferences.json': {'sha256': '1'}}}
        with patch.object(lab, 'source_manifest', return_value=snap), \
             patch.object(lab.time, 'sleep'), \
             patch.object(lab, 'write_archive', side_effect=[ValueError('Source changed while archiving: settings/preferences.json'), None]) as writer:
            result = lab.sync()
        self.assertEqual(result['sha256'], 'abc123456789')
        self.assertEqual(writer.call_count, 2)

        with patch.object(lab, 'source_manifest', return_value=snap), \
             patch.object(lab.time, 'sleep'), \
             patch.object(lab, 'write_archive', side_effect=ValueError('Source changed while archiving: scripts/app.py')) as writer:
            with self.assertRaisesRegex(ValueError, 'scripts/app.py'):
                lab.sync()
        self.assertEqual(writer.call_count, 1)


class FreshnessAndRefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / 'repo'
        self.repo.mkdir()
        (self.repo / 'VERSION').write_text('0.1.0-dev.1\n')
        (self.repo / 'packages').mkdir()
        (self.repo / 'packages/pacman.txt').write_text('hyprland\ngtk4\n')
        (self.repo / 'packages/aur.txt').write_text('')
        (self.repo / 'packages/stow.txt').write_text('hypr\n')
        (self.repo / 'hypr/.config/hypr').mkdir(parents=True)
        (self.repo / 'hypr/.config/hypr/hyprland.lua').write_text('return {}\n')
        (self.repo / 'native/shell/src').mkdir(parents=True)
        (self.repo / 'native/shell/src/main.rs').write_text('fn main() {}\n')
        (self.repo / 'scripts/vm').mkdir(parents=True)
        (self.repo / 'scripts/vm/provision.sh').write_text('#!/bin/bash\n')
        (self.repo / 'scripts/ui.py').write_text('print("v1")\n')
        # Absolute ISO chroot symlinks outside VM baseline inputs must not break fingerprinting.
        (self.repo / 'iso/airootfs/etc').mkdir(parents=True)
        (self.repo / 'iso/airootfs/etc/localtime').symlink_to('/usr/share/zoneinfo/UTC')

    def test_freshness_distinguishes_script_edits_from_baseline_drift(self):
        now = 1_800_000_000.0
        base_fp = freshness.compute_fingerprint(self.repo)
        meta = {'baseline_fingerprint': base_fp, 'arch_updated_at': now - 3 * 86400}

        # Script-only edit AND existing Stow file content edit stay fresh!
        (self.repo / 'scripts/ui.py').write_text('print("v2")\n')
        (self.repo / 'hypr/.config/hypr/hyprland.lua').write_text('return { v = 2 }\n')
        report = freshness.assess_freshness(self.repo, meta, now=now)
        self.assertEqual(report['status'], 'fresh')
        self.assertEqual(report['drifted_areas'], [])
        self.assertEqual(report['refresh_plan'], [])

        # Adding a new Stow config path triggers stow_layout drift.
        (self.repo / 'hypr/.config/hypr/extra.lua').write_text('return {}\n')
        report = freshness.assess_freshness(self.repo, meta, now=now)
        self.assertEqual(report['status'], 'needs-refresh')
        self.assertIn('stow_layout', report['drifted_areas'])
        self.assertIn('stow_layout', report['refresh_plan'])
        self.assertNotIn('sysupgrade', report['refresh_plan'])

        # Rust shell edit triggers rust_shell rebuild.
        (self.repo / 'native/shell/src/main.rs').write_text('fn main() { println!("v2"); }\n')
        report = freshness.assess_freshness(self.repo, meta, now=now)
        self.assertIn('rust_shell', report['drifted_areas'])
        self.assertIn('rust_shell', report['refresh_plan'])

        # Package change triggers packages + reboot.
        (self.repo / 'packages/pacman.txt').write_text('hyprland\ngtk4\nwl-clipboard\n')
        report = freshness.assess_freshness(self.repo, meta, now=now)
        self.assertIn('packages', report['drifted_areas'])
        self.assertIn('reboot', report['refresh_plan'])

    def test_arch_age_and_version_thresholds(self):
        now = 1_800_000_000.0
        base_fp = freshness.compute_fingerprint(self.repo)

        aging = freshness.assess_freshness(self.repo, {'baseline_fingerprint': base_fp, 'arch_updated_at': now - 16 * 86400}, now=now)
        self.assertEqual(aging['status'], 'aging')

        stale = freshness.assess_freshness(self.repo, {'baseline_fingerprint': base_fp, 'arch_updated_at': now - 30 * 86400}, now=now)
        self.assertEqual(stale['status'], 'needs-refresh')
        self.assertIn('sysupgrade', stale['refresh_plan'])
        self.assertIn('reboot', stale['refresh_plan'])

        (self.repo / 'VERSION').write_text('0.2.0\n')
        bumped = freshness.assess_freshness(self.repo, {'baseline_fingerprint': base_fp, 'arch_updated_at': now - 2 * 86400}, now=now)
        self.assertEqual(bumped['status'], 'needs-refresh')
        self.assertTrue(bumped['version_changed'])

    def test_promotion_strategy_adapts_to_tight_vs_plentiful_disk(self):
        tight = freshness.plan_promotion_strategy(free_disk_gb=6.0, golden_size_gb=6.9)
        self.assertEqual(tight['strategy'], 'commit-inplace')

        plenty = freshness.plan_promotion_strategy(free_disk_gb=15.0, golden_size_gb=6.9, keep_previous=True)
        self.assertEqual(plenty['strategy'], 'copy-flatten')
        self.assertTrue(plenty['keep_previous'])

        with self.assertRaisesRegex(RuntimeError, 'Not enough free disk for --keep-previous'):
            freshness.plan_promotion_strategy(free_disk_gb=6.0, golden_size_gb=6.9, keep_previous=True)

    def test_desktop_branch_baseline_impact_classifier(self):
        self.assertEqual(desktop_branch._vm_baseline_impact(['scripts/settings_app.py', 'themes/sea_glass/theme.toml']), [])
        self.assertEqual(
            desktop_branch._vm_baseline_impact(['packages/pacman.txt', 'native/shell/src/bar.rs']),
            ['packages', 'rust_shell'],
        )

    def test_incremental_refresh_commits_inplace_and_updates_fingerprint(self):
        vm_root = Path(self.tmp.name) / 'vm'
        vm_root.mkdir()
        (vm_root / lab.MARKER).write_text('dotfiles-desktop-lab-v1\n')
        (vm_root / 'desktop.qcow2').write_bytes(b'golden-content')
        (vm_root / 'OVMF_VARS.fd').write_bytes(b'vars')
        (vm_root / 'checkpoint-base.fd').write_bytes(b'vars')
        (vm_root / 'id_ed25519').write_text('k')
        (vm_root / 'seed.iso').write_bytes(b's')
        prof = {
            'schema': 1, 'lab': str(vm_root), 'container': 'c', 'port': 22222,
            'graphics': 'gl', 'memory_mb': 4096, 'cpus': 4, 'tools_image': 'sha256:t',
            'base_sha256': lab.BASE_SHA256, 'baseline': 'base',
        }
        (vm_root / 'profile.json').write_text(json.dumps(prof))
        old_fp = freshness.compute_fingerprint(self.repo)
        (vm_root / 'checkpoint-base.json').write_text(json.dumps({
            'schema': 1, 'role': 'healthy-baseline', 'profile': prof,
            'host_source_sha256': 'old', 'time': time.time() - 86400,
            'baseline_fingerprint': old_fp, 'arch_updated_at': time.time() - 86400,
        }))

        with patch.object(lab, 'container_state', return_value=None), \
             patch.object(lab, 'checkpoint'), \
             patch.object(lab, 'tools', side_effect=_fake_tools):
            pool.init_pool(vm_root)

        # Drift Rust shell so refresh only runs rust_shell + fstrim (no sysupgrade or reboot).
        (self.repo / 'native/shell/src/main.rs').write_text('fn main() { /* updated */ }\n')

        with patch.object(pool, '_container_running', return_value=False), \
             patch.object(pool, '_stop_slot_container'), \
             patch.object(pool, 'host_disk', return_value={'total_gb': 140.0, 'free_gb': 1.5}), \
             patch.object(lab, 'tools', side_effect=_fake_tools), \
             patch.object(lab, 'source_manifest', return_value={'sha256': 'newsha', 'files': {}}), \
             patch.object(lab, 'deploy', return_value={'sha256': 'newsha', 'files': {}}), \
             patch.object(lab, 'ssh') as ssh_mock, \
             patch.object(lab, 'stop'), \
             patch.object(agent, 'ready', return_value={'ok': True}), \
             patch.object(agent, 'activate_source', return_value={'restarted': ['kanso-shell']}), \
             patch.object(agent, 'health', return_value={'ok': True}), \
             patch.object(agent, 'probe', return_value='{}'):
            result = agent.refresh_baseline(vm_root, self.repo, skip_verify=True)

        self.assertTrue(result['refreshed'])
        self.assertEqual(result['executed_steps'], ['rust_shell', 'fstrim'])
        self.assertEqual(result['promotion']['strategy'], 'commit-inplace')
        self.assertEqual(result['freshness']['status'], 'fresh')
        self.assertEqual(stat.S_IMODE((vm_root / 'golden/base.qcow2').stat().st_mode), 0o444)
        self.assertEqual(ssh_mock.call_count, 2)
        stow_cmds = freshness.guest_refresh_commands(['stow_layout'])
        self.assertEqual(len(stow_cmds), 1)
        self.assertIn('cd -P "$HOME/.local/share/kanso/source"', stow_cmds[0][1])
        self.assertIn('cur.resolve().is_relative_to(root)', stow_cmds[0][1])
        self.assertIn('dst.resolve().is_relative_to(root)', stow_cmds[0][1])


if __name__ == '__main__':
    unittest.main()
