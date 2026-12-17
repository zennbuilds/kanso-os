from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import subprocess
import shlex
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

VM = Path(__file__).resolve().parents[1]/'scripts/vm'
sys.path.insert(0,str(VM))
import lab
import agent
from deploy_guest import apply, checkout_root, inspect
from ui_selectors import resolve


class LabCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.lab = self.root/'lab'
        self.lab.mkdir()
        (self.lab/lab.MARKER).write_text('dotfiles-desktop-lab-v1\n')
        for name,value in [('LAB',self.lab),('REPO',self.root/'repo'),('IMAGE',lab.TOOLS_TAG),('CONTAINER','isolated-test-lab'),('PORT',22222),('EVIDENCE',None)]:
            ctx = patch.object(lab,name,value)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.config = dict(schema=1,lab=str(self.lab),container='isolated-test-lab',port=22222,
                           graphics='gl',memory_mb=4096,cpus=4,tools_image='sha256:fixed',base_sha256=lab.BASE_SHA256,baseline=None)
        (self.lab/'profile.json').write_text(json.dumps(self.config))

    def test_machine_output_is_one_json_object_on_success_and_failure(self):
        for failed in (None, RuntimeError, SystemExit):
            def command(args, response):
                print('progress including {braces}')
                response['evidence'] = '/external/run'
                response['data'] = {'stdout':'hello\nworld', 'exit_code':7 if failed else 0}
                if failed:
                    raise failed('guest command failed')
                response['result'] = 'passed'
                return 0
            stdout, stderr = io.StringIO(), io.StringIO()
            with patch.object(sys,'argv',['agent.py','--json','exec','fixture']), patch.object(agent,'dispatch',side_effect=command), redirect_stdout(stdout), redirect_stderr(stderr):
                code = agent.main()
            data = json.loads(stdout.getvalue())
            self.assertEqual(code, 1 if failed else 0)
            self.assertEqual(data['result'], 'failed' if failed else 'passed')
            self.assertEqual(data['evidence'], '/external/run')
            self.assertEqual(data['data']['stdout'], 'hello\nworld')
            self.assertNotIn('progress', stdout.getvalue())
            self.assertIn('progress', stderr.getvalue())

    def test_machine_output_routes_uncaptured_child_output_to_stderr(self):
        code = '''import agent, lab, sys
from unittest.mock import patch
def command(args, response):
    lab.run([sys.executable, '-c', 'print("child progress")'])
    response['result'] = 'passed'
    return 0
with patch.object(sys, 'argv', ['agent.py', '--json', 'doctor']), patch.object(agent, 'dispatch', command):
    raise SystemExit(agent.main())
'''
        result = subprocess.run([sys.executable, '-c', code], env={**os.environ, 'PYTHONPATH':str(VM)}, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['result'], 'passed')
        self.assertIn('child progress', result.stderr)

    def test_machine_exec_keeps_guest_output_and_failure_evidence(self):
        import argparse
        args = argparse.Namespace(action='exec',command='fixture',timeout=10)
        reply = {'schema':1,'operation':'exec','result':'failed','evidence':None,'data':None}
        error = subprocess.CalledProcessError(7,'fixture',output=b'partial',stderr=b'reason')
        with patch.object(agent.deployment,'require_checkout'), patch.object(lab,'source_manifest',return_value={'sha256':'fixture','files':{}}), patch.object(agent,'identity'), patch.object(agent,'collect'), patch.object(lab,'desktop_command',side_effect=error), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with self.assertRaises(subprocess.CalledProcessError):
                agent.execute(args, reply)
        self.assertEqual(reply['data'], {'stdout':'partial','stderr':'reason','exit_code':7})
        self.assertEqual(json.loads((Path(reply['evidence'])/'run.json').read_text())['result'],'failed')
        self.assertNotIn('files',reply['source'])

    def test_desktop_deadline_stops_guest_command_and_children_with_partial_output(self):
        # Run the real desktop wrapper and GNU timeout against harmless local
        # processes. Only compositor discovery is a fixture; no SSH/VM/display.
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        hyprctl = bin_dir / 'hyprctl'
        instances = json.dumps([{'pid':os.getpid(), 'instance':'fixture', 'wl_socket':'wayland-fixture'}])
        hyprctl.write_text('#!/bin/sh\nprintf "%s\\n" '+shlex.quote(instances)+'\n')
        hyprctl.chmod(0o755)
        pid_file = self.root / 'child.pid'
        child_program = (
            'import subprocess,sys,time; from pathlib import Path; '
            'child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"]); '
            f'Path({str(pid_file)!r}).write_text(str(child.pid)); '
            'print("partial stdout",flush=True); print("partial stderr",file=sys.stderr,flush=True); '
            'time.sleep(60)'
        )
        def local_ssh(command, **kwargs):
            return subprocess.run(command, shell=True, check=True,
                                  env={**os.environ,'PATH':str(bin_dir)+os.pathsep+os.environ['PATH']}, **kwargs)
        started = time.monotonic()
        with patch.object(lab, 'ssh', side_effect=local_ssh):
            with self.assertRaises(subprocess.CalledProcessError) as failure:
                lab.desktop_command(shlex.quote(sys.executable)+' -c '+shlex.quote(child_program),
                                    capture_output=True, timeout=.7)
        self.assertEqual(failure.exception.returncode, 124)
        self.assertIn(b'partial stdout', failure.exception.stdout)
        self.assertIn(b'partial stderr', failure.exception.stderr)
        self.assertLess(time.monotonic()-started, 4)
        child = int(pid_file.read_text())
        status = Path(f'/proc/{child}/stat')
        if status.exists():
            self.assertEqual(status.read_text().split()[2], 'Z', 'Timed-out child remains running')

    def test_desktop_deadline_rejects_unbounded_values_before_ssh(self):
        with patch.object(lab, 'ssh') as ssh:
            for timeout in (0, -1, float('nan'), float('inf'), None):
                with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                    lab.desktop_command('fixture', timeout=timeout)
            ssh.assert_not_called()

    def test_machine_exec_keeps_partial_output_on_transport_timeout(self):
        import argparse
        args = argparse.Namespace(action='exec', command='fixture', timeout=10)
        reply = {'schema':1,'operation':'exec','result':'failed','evidence':None,'data':None}
        error = subprocess.TimeoutExpired('ssh', 20, output=b'partial', stderr=b'transport failed')
        with patch.object(agent.deployment,'require_checkout'), patch.object(lab,'source_manifest',return_value={'sha256':'fixture','files':{}}), patch.object(agent,'identity'), patch.object(agent,'collect'), patch.object(lab,'desktop_command',side_effect=error), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with self.assertRaises(subprocess.TimeoutExpired):
                agent.execute(args, reply)
        self.assertEqual(reply['data'], {'stdout':'partial','stderr':'transport failed','exit_code':None})
        self.assertEqual(json.loads((Path(reply['evidence'])/'run.json').read_text())['result'], 'failed')

    def test_wait_ui_waits_for_async_work_and_retains_expected_notices(self):
        busy = dict(busy=True,pending=0,notice='')
        pending = dict(busy=False,pending=1,notice='')
        done = dict(busy=False,pending=0,notice='Expected validation message')
        with patch.object(lab,'ui',side_effect=[busy,pending,done,done]) as ui, patch.object(lab.time,'sleep'):
            self.assertEqual(lab.wait_ui(), done)
            self.assertEqual(ui.call_count,4)
        with patch.object(lab,'ui') as ui:
            with self.assertRaises(ValueError):
                lab.wait_ui(timeout=0)
            ui.assert_not_called()
        with patch.object(lab.time,'monotonic',side_effect=[0,0,2]), patch.object(lab,'ui',return_value=busy), patch.object(lab.time,'sleep'):
            with self.assertRaisesRegex(RuntimeError,'settle'):
                lab.wait_ui(timeout=1)

    def test_profile_keeps_exact_tools_and_hardware(self):
        with patch.dict(os.environ,{},clear=True), patch.object(lab,'run') as command:
            self.assertEqual(lab.profile(),self.config)
            command.assert_not_called()
            self.assertEqual(lab.IMAGE,'sha256:fixed')
        with patch.dict(os.environ,{'DOTFILES_VM_GRAPHICS':'software'}):
            with self.assertRaisesRegex(RuntimeError,'conflicts'):
                lab.profile()

    def test_foreign_container_is_never_controlled(self):
        state = dict(Config={'Labels':{'io.dotfiles.lab-dir':'/another/lab'}},Mounts=[{'Destination':'/lab','Source':str(self.lab)}],State={'Running':True})
        with patch.object(lab.subprocess,'run',return_value=subprocess.CompletedProcess([],0,json.dumps([state]).encode())):
            with self.assertRaisesRegex(RuntimeError,'not owned'):
                lab.container_state()

    def test_nested_lease_and_cross_process_exclusion(self):
        import sessions
        state = sessions.claim(self.lab, lab.REPO, 'test owner')
        try:
            with lab.lease('test operation'), lab.lease('nested'):
                code='import lab\nwith lab.lease("competitor"): pass'
                result=subprocess.run([sys.executable,'-c',code],env={**os.environ,'DOTFILES_VM_DIR':str(self.lab),'PYTHONPATH':str(VM)},capture_output=True)
                self.assertNotEqual(result.returncode,0)
                self.assertIn(b'Lab busy',result.stderr)
                self.assertIn('test operation',(self.lab/'agent.lock').read_text())
            with lab.lease('next operation'):
                self.assertEqual(sessions.status(self.lab)['id'], state['id'])
        finally:
            sessions.release(self.lab, lab.REPO)

    def test_ready_wakes_suspended_guest_before_ssh(self):
        with patch.object(lab,'status',return_value={'status':'suspended'}),patch.object(lab,'qmp') as qmp,redirect_stdout(io.StringIO()):
            agent.wake()
            qmp.assert_called_once_with('system_wakeup')
        with patch.object(lab,'status',return_value={'status':'paused'}),patch.object(lab,'qmp') as qmp:
            agent.wake()
            qmp.assert_not_called()

    def test_batched_health_requires_identity_display_services_and_real_frame(self):
        valid=dict(identity='desktop-lab:tester',locked=False,config_errors='',
                   monitors=[{'dpmsStatus':True}],system_services='active\nactive\nactive',
                   audio_services='active\nactive',frame_valid=True,idle_guard='active',
                   boot_id='fixture',toolkit_packages='versions',desktop_frame_sha256='hash',failed_units='')
        self.assertEqual(agent.validate_health(valid,'debug')['boot_id'],'fixture')
        for update in ({'identity':'foreign:tester'},{'locked':True},{'config_errors':'invalid'},
                       {'monitors':[]},{'system_services':'active\ninactive\nactive'},
                       {'audio_services':'inactive\nactive'},{'frame_valid':False},{'idle_guard':'inactive'}):
            with self.subTest(update=update),self.assertRaises(RuntimeError):
                agent.validate_health({**valid,**update},'debug')
        agent.validate_health({**valid,'idle_guard':'inactive'},'native')

    def test_final_health_failure_keeps_activation_pending(self):
        snapshot = {'sha256':'same','scopes':[],'files':{}}
        agent.deployment.record_deploy(self.lab, lab.REPO, snapshot)
        state=agent.deployment.read(self.lab);state['activation_pending']=['scripts/gtk_menu.py']
        agent.deployment.write(self.lab,state)
        with patch.object(agent,'ready',return_value={}),patch.object(agent,'health',side_effect=RuntimeError('bad frame')), \
             patch.object(lab,'source_manifest',return_value=snapshot), \
             patch.object(lab,'inspect_source',return_value={'changed':[],'removed':[]}), \
             patch.object(agent,'activate_source',return_value={}):
            with self.assertRaisesRegex(RuntimeError,'bad frame'):
                agent.ready_source()
        self.assertEqual(agent.deployment.read(self.lab)['activation_pending'],['scripts/gtk_menu.py'])

    def test_idle_guard_is_guest_runtime_state_and_does_not_change_preferences(self):
        with patch.object(lab,'desktop_command') as desktop,patch.object(agent,'probe',return_value='active'):
            self.assertEqual(agent.apply_idle(),'debug')
            self.assertIn('--what=idle',desktop.call_args.args[0])
            self.assertNotIn('sleep:',desktop.call_args.args[0])
            (self.lab/'idle-policy.json').write_text('{"mode":"native"}')
            self.assertEqual(agent.apply_idle(),'native')
            self.assertEqual(desktop.call_args.args[0],'systemctl --user stop dotfiles-vm-idle-guard.service')

    def test_click_checks_bounds_before_sending_input(self):
        with patch.object(lab,'qmp') as qmp:
            with self.assertRaises(ValueError):
                lab.click(1600,100,1600,1000)
            qmp.assert_not_called()
            lab.click(1599,999,1600,1000)
            self.assertEqual(qmp.call_args_list[0].args[1]['events'][0]['data']['value'],32767)
            self.assertFalse(qmp.call_args_list[-1].args[1]['events'][0]['data']['down'])

    def test_ssh_has_a_default_deadline_and_accepts_explicit_long_operations(self):
        with patch.object(lab,'run') as run:
            lab.ssh('true')
            self.assertEqual(run.call_args.kwargs['timeout'],60)
            lab.ssh('long-test',timeout=600)
            self.assertEqual(run.call_args.kwargs['timeout'],600)

    def test_source_fingerprint_includes_uncommitted_content_deletions_and_modes(self):
        lab.REPO.mkdir()
        subprocess.run(['git','init','-q',str(lab.REPO)],check=True)
        (lab.REPO/'.gitignore').write_text('secret\n')
        (lab.REPO/'code.py').write_text('old')
        (lab.REPO/'secret').write_text('private')
        subprocess.run(['git','-C',str(lab.REPO),'add','.'],check=True)
        first=lab.source_manifest()
        self.assertNotIn('secret',first['files'])
        (lab.REPO/'code.py').write_text('new')
        second=lab.source_manifest()
        self.assertNotEqual(first['sha256'],second['sha256'])
        (lab.REPO/'code.py').chmod(0o755)
        self.assertNotEqual(second['sha256'],lab.source_manifest()['sha256'])
        (lab.REPO/'code.py').unlink()
        self.assertNotIn('code.py',lab.source_manifest()['files'])
        with self.assertRaises(ValueError):
            lab.source_manifest(['../outside'])

    def test_failed_run_keeps_outcome_and_distinct_evidence(self):
        with patch.object(lab,'source_manifest',return_value={'sha256':'test'}),patch.object(agent,'collect') as collect, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'broken'):
                with agent.evidence('test') as (first,manifest):
                    raise RuntimeError('broken')
            collect.assert_called_once_with(first)
            self.assertEqual(json.loads((first/'run.json').read_text())['result'],'failed')
            with agent.evidence('test') as (second,manifest):
                pass
            self.assertNotEqual(first,second)
            self.assertEqual(json.loads((second/'run.json').read_text())['result'],'passed')

    def test_reset_requires_a_verified_baseline_before_stopping(self):
        with patch.object(lab,'stop') as stop:
            with self.assertRaisesRegex(RuntimeError,'No healthy baseline'):
                agent.reset()
            stop.assert_not_called()

    def test_startup_sync_skips_transfer_and_activation_when_real_guest_matches(self):
        snapshot = {'sha256':'same','scopes':[],'files':{'scripts/gtk_menu.py':{'sha256':'a'}}}
        agent.deployment.record_deploy(self.lab, lab.REPO, snapshot)
        state = agent.deployment.read(self.lab)
        state['activation_pending'] = []
        agent.deployment.write(self.lab, state)
        with patch.object(agent,'ready',return_value={'healthy':True}), patch.object(agent,'health',return_value={'healthy':True}), \
             patch.object(lab,'source_manifest',return_value=snapshot), \
             patch.object(lab,'inspect_source',return_value={'changed':[],'removed':[]}), \
             patch.object(lab,'deploy') as deploy, patch.object(agent,'activate_source') as activate:
            result = agent.ready_source()
        deploy.assert_not_called()
        activate.assert_not_called()
        self.assertFalse(result['source_sync']['transferred'])
        self.assertEqual(result['desktop'], {'healthy':True})

    def test_startup_repairs_guest_drift_and_retries_failed_activation(self):
        snapshot = {'sha256':'same','scopes':[],'files':{'scripts/gtk_menu.py':{'sha256':'a'}}}
        agent.deployment.record_deploy(self.lab, lab.REPO, snapshot)
        state = agent.deployment.read(self.lab)
        state['activation_pending'] = []
        agent.deployment.write(self.lab, state)
        def publish(**kwargs):
            agent.deployment.record_deploy(self.lab, lab.REPO, kwargs['snapshot'])
            return kwargs['snapshot']
        with patch.object(agent,'ready'), patch.object(agent,'health',return_value={}), \
             patch.object(lab,'source_manifest',return_value=snapshot), \
             patch.object(lab,'inspect_source',return_value={'changed':['scripts/gtk_menu.py'],'removed':[]}), \
             patch.object(lab,'deploy',side_effect=publish) as deploy, \
             patch.object(agent,'activate_source',side_effect=RuntimeError('restart failed')):
            with self.assertRaisesRegex(RuntimeError,'restart failed'):
                agent.ready_source()
            deploy.assert_called_once_with(snapshot=snapshot, transfer=['scripts/gtk_menu.py'])
        self.assertEqual(agent.deployment.read(self.lab)['activation_pending'], ['scripts/gtk_menu.py'])
        with patch.object(agent,'ready'), patch.object(agent,'health',return_value={}), \
             patch.object(lab,'source_manifest',return_value=snapshot), \
             patch.object(lab,'inspect_source',return_value={'changed':[],'removed':[]}), \
             patch.object(lab,'deploy') as deploy, patch.object(agent,'activate_source',return_value={}) as activate:
            agent.ready_source()
        deploy.assert_not_called()
        activate.assert_called_once_with(['scripts/gtk_menu.py'])
        self.assertEqual(agent.deployment.read(self.lab)['activation_pending'], [])

    def test_startup_installation_boundary_and_foreign_checkout_refuse_before_copy(self):
        snapshot = {'sha256':'same','scopes':[],'files':{}}
        agent.deployment.record_deploy(self.lab, lab.REPO, snapshot)
        with patch.object(agent,'ready'), patch.object(lab,'source_manifest',return_value=snapshot), \
             patch.object(lab,'inspect_source',return_value={'changed':['packages/pacman.txt'],'removed':[]}), \
             patch.object(lab,'deploy') as deploy:
            with self.assertRaisesRegex(RuntimeError,'no source was copied'):
                agent.ready_source()
            deploy.assert_not_called()
        with patch.object(lab,'REPO',self.root/'foreign'), patch.object(agent,'ready') as ready:
            with self.assertRaisesRegex(RuntimeError,'another checkout'):
                agent.ready_source()
            ready.assert_not_called()

    def test_rendered_guest_preferences_are_preserved_until_host_input_changes(self):
        snapshot = {'sha256':'same','scopes':[],'files':{'settings/preferences.json':{'sha256':'original'}}}
        agent.deployment.record_deploy(self.lab, lab.REPO, snapshot)
        state = agent.deployment.read(self.lab)
        state['activation_pending'] = []
        agent.deployment.write(self.lab, state)
        with patch.object(agent,'ready',return_value={}), patch.object(agent,'health',return_value={}), \
             patch.object(lab,'source_manifest',return_value=snapshot), \
             patch.object(lab,'inspect_source',return_value={'changed':[],'removed':[]}) as inspect_source, \
             patch.object(agent,'activate_source'):
            agent.ready_source()
            self.assertEqual(inspect_source.call_args.args[0]['preserve'], ['settings/preferences.json'])
            snapshot['files']['settings/preferences.json'] = {'sha256':'host-edit'}
            agent.ready_source()
            self.assertEqual(inspect_source.call_args.args[0]['preserve'], [])

    def test_host_input_change_activates_even_if_guest_bytes_already_match(self):
        old = {'sha256':'old','scopes':[],'files':{'scripts/gtk_menu.py':{'sha256':'old'}}}
        snapshot = {'sha256':'new','scopes':[],'files':{'scripts/gtk_menu.py':{'sha256':'new'}}}
        agent.deployment.record_deploy(self.lab,lab.REPO,old)
        state=agent.deployment.read(self.lab);state['activation_pending']=[]
        agent.deployment.write(self.lab,state)
        with patch.object(agent,'ready',return_value={}),patch.object(agent,'health',return_value={}), \
             patch.object(lab,'source_manifest',return_value=snapshot), \
             patch.object(lab,'inspect_source',return_value={'changed':[],'removed':[]}), \
             patch.object(lab,'deploy') as deploy,patch.object(agent,'activate_source',return_value={}) as activate:
            agent.ready_source()
        deploy.assert_not_called()
        activate.assert_called_once_with(['scripts/gtk_menu.py'])

    def test_unlock_restores_keyboard_layout_even_if_password_fails(self):
        def reply(command,**kwargs):
            data=b'{"str":"de"}' if 'getoption' in command else b'123'
            return subprocess.CompletedProcess([],0,data,b'')
        with patch.object(lab,'ssh',side_effect=reply),patch.object(lab,'desktop_command') as desktop,patch.object(lab,'type_password'),patch.object(lab.time,'sleep'):
            with self.assertRaisesRegex(RuntimeError,'did not accept'):
                lab.unlock()
            self.assertEqual(desktop.call_args.args[0],'hyprctl keyword input:kb_layout de')

    def test_recovery_requires_baseline_before_forcing_stop(self):
        with patch.object(lab,'qmp') as qmp:
            with self.assertRaisesRegex(RuntimeError,'No healthy baseline'):
                agent.recover()
            qmp.assert_not_called()

    def test_snapshot_restore_rejects_hardware_mismatch_before_qemu_img(self):
        (self.lab/'checkpoint-test.fd').write_bytes(b'firmware')
        wrong={**self.config,'graphics':'software'}
        (self.lab/'checkpoint-test.json').write_text(json.dumps({'profile':wrong}))
        with patch.object(lab,'container_state',return_value=None),patch.object(lab,'tools') as tools:
            with self.assertRaisesRegex(RuntimeError,'profile differs'):
                lab.checkpoint('test',restore=True)
            tools.assert_not_called()


class DeployCase(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'guest'
        self.root.mkdir()
        self.registry=Path(self.tmp.name)/'registry.json'
        self.archive=Path(self.tmp.name)/'source.tar.gz'

    def test_deployment_follows_relocated_source_and_refuses_broken_registration(self):
        home = Path(self.tmp.name)
        legacy = home/'dotfiles'
        legacy.mkdir()
        self.assertEqual(checkout_root(home), legacy)
        source = home/'.local/share/kanso/source'
        source.parent.mkdir(parents=True)
        moved = home/'Desktop source'
        moved.mkdir()
        source.symlink_to(moved)
        self.assertEqual(checkout_root(home), moved)
        moved.rmdir()
        with self.assertRaisesRegex(ValueError, 'broken'):
            checkout_root(home)
        source.unlink()
        legacy.rmdir()
        self.assertEqual(checkout_root(home), home/'desktop')

    def export(self, files, scopes=()):
        with tarfile.open(self.archive,'w:gz') as archive:
            for name,data in files.items():
                item=tarfile.TarInfo(name)
                item.size=len(data)
                item.mode=0o644
                archive.addfile(item,io.BytesIO(data))
        import hashlib
        return {'schema':1,'sha256':'export','scopes':list(scopes),'files':{name:{'sha256':hashlib.sha256(data).hexdigest(),'mode':0o644} for name,data in files.items()}}

    def test_scoped_deploy_prunes_only_owned_selected_paths(self):
        apply(self.root,self.archive,self.export({'scripts/old.py':b'old','settings/prefs.json':b'pref'}),self.registry)
        (self.root/'personal').write_text('keep')
        manifest=self.export({'scripts/new.py':b'new'},['scripts'])
        self.assertEqual(apply(self.root,self.archive,manifest,self.registry),['scripts/old.py'])
        self.assertFalse((self.root/'scripts/old.py').exists())
        self.assertEqual((self.root/'settings/prefs.json').read_text(),'pref')
        self.assertEqual((self.root/'personal').read_text(),'keep')
        registry=json.loads(self.registry.read_text())
        self.assertIn('settings/prefs.json',registry['files'])
        self.assertEqual(registry['last_export_scopes'],['scripts'])

    def test_startup_inspection_detects_real_bytes_modes_and_owned_deletions(self):
        initial=self.export({'scripts/a.py':b'first','scripts/old.py':b'old'})
        apply(self.root,self.archive,initial,self.registry)
        desired=self.export({'scripts/a.py':b'first'})
        (self.root/'unmanaged').write_text('keep')
        self.assertEqual(inspect(self.root,desired,self.registry), {'changed':[],'removed':['scripts/old.py'],'stow_changes':[]})
        (self.root/'scripts/a.py').chmod(0o755)
        self.assertEqual(inspect(self.root,desired,self.registry)['changed'], ['scripts/a.py'])
        (self.root/'scripts/a.py').chmod(0o644)
        (self.root/'scripts/a.py').write_bytes(b'guest edits')
        self.assertEqual(inspect(self.root,desired,self.registry)['changed'], ['scripts/a.py'])
        self.assertEqual((self.root/'unmanaged').read_text(),'keep')

    def test_startup_inspection_does_not_follow_escaping_parent(self):
        outside=Path(self.tmp.name)/'outside'
        outside.mkdir()
        (self.root/'scripts').symlink_to(outside,target_is_directory=True)
        with self.assertRaisesRegex(ValueError,'escapes'):
            inspect(self.root,self.export({'scripts/a.py':b'wrong'}),self.registry)

    def test_existing_stow_config_edits_reload_but_new_paths_require_installation(self):
        name='hypr/.config/hypr/hyprland.lua'
        initial=self.export({name:b'old'})
        apply(self.root,self.archive,initial,self.registry)
        desired=self.export({name:b'new','hypr/.config/hypr/new.lua':b'new'})
        result=inspect(self.root,desired,self.registry)
        self.assertEqual(result['changed'], [name,'hypr/.config/hypr/new.lua'])
        self.assertEqual(result['stow_changes'], ['hypr/.config/hypr/new.lua'])
        self.assertEqual(agent.activation_requirements(result['changed'], result['stow_changes']),
                         ['hypr/.config/hypr/new.lua'])

    def test_partial_transfer_keeps_unchanged_files_and_rejects_guest_races(self):
        initial=self.export({'scripts/a.py':b'old','scripts/b.py':b'keep'})
        apply(self.root,self.archive,initial,self.registry)
        desired=self.export({'scripts/a.py':b'new','scripts/b.py':b'keep'})
        metadata=(self.root/'scripts/b.py').stat().st_mtime_ns
        with tarfile.open(self.archive,'w:gz') as archive:
            item=tarfile.TarInfo('scripts/a.py'); item.size=3; item.mode=0o644
            archive.addfile(item,io.BytesIO(b'new'))
        desired['transfer']=['scripts/a.py']
        (self.root/'scripts/b.py').write_bytes(b'guest race')
        with self.assertRaisesRegex(ValueError,'Untransferred'):
            apply(self.root,self.archive,desired,self.registry)
        self.assertEqual((self.root/'scripts/a.py').read_bytes(),b'old')
        (self.root/'scripts/b.py').write_bytes(b'keep')
        metadata=(self.root/'scripts/b.py').stat().st_mtime_ns
        apply(self.root,self.archive,desired,self.registry)
        self.assertEqual((self.root/'scripts/a.py').read_bytes(),b'new')
        self.assertEqual((self.root/'scripts/b.py').stat().st_mtime_ns,metadata)

    def test_partial_transfer_can_preserve_rendered_outputs_and_prune_deletions(self):
        initial=self.export({'scripts/old.py':b'old','settings/preferences.json':b'input'})
        apply(self.root,self.archive,initial,self.registry)
        desired=self.export({'settings/preferences.json':b'input'})
        desired.update(transfer=[], preserve=['settings/preferences.json'])
        (self.root/'settings/preferences.json').write_bytes(b'rendered output')
        with tarfile.open(self.archive,'w:gz'):
            pass
        self.assertEqual(apply(self.root,self.archive,desired,self.registry),['scripts/old.py'])
        self.assertEqual((self.root/'settings/preferences.json').read_bytes(),b'rendered output')

    def test_symlink_parent_escape_is_rejected_without_touching_outside(self):
        outside=Path(self.tmp.name)/'outside'
        outside.mkdir()
        (self.root/'scripts').symlink_to(outside,target_is_directory=True)
        manifest=self.export({'scripts/harm.py':b'wrong'})
        with self.assertRaisesRegex(ValueError,'escapes'):
            apply(self.root,self.archive,manifest,self.registry)
        self.assertFalse((outside/'harm.py').exists())

    def test_tampered_archive_is_rejected_before_writing(self):
        manifest=self.export({'file':b'data'})
        manifest['files']['file']['sha256']='wrong'
        with self.assertRaisesRegex(ValueError,'content differs'):
            apply(self.root,self.archive,manifest,self.registry)
        self.assertFalse((self.root/'file').exists())

    def test_archive_mismatch_is_rejected_before_pruning(self):
        manifest=self.export({'file':b'data'})
        manifest['files']['absent']={}
        (self.root/'file').write_text('existing')
        with self.assertRaisesRegex(ValueError,'does not match'):
            apply(self.root,self.archive,manifest,self.registry)
        self.assertEqual((self.root/'file').read_text(),'existing')


class SelectorCase(unittest.TestCase):
    def test_semantic_row_survives_path_changes(self):
        for index in ('2','9'):
            widgets=[dict(path='0:'+index+'.0',mapped=True,type='Label',text='Pointer speed',classes=['row-name']),dict(path='0:'+index+'.1',mapped=True,type='Scale'),dict(path='0:15.1',mapped=True,type='Scale')]
            self.assertEqual(resolve(widgets,{'row':'Pointer speed','type':'Scale'})['path'],'0:'+index+'.1')

    def test_ambiguous_buttons_fail_instead_of_clicking_first(self):
        widgets=[dict(path='0:1',mapped=True,type='Button',text='Save'),dict(path='0:2',mapped=True,type='Button',text='Save')]
        with self.assertRaisesRegex(ValueError,'exactly once'):
            resolve(widgets,{'type':'Button','text':'Save'})


if __name__=='__main__':
    unittest.main()
