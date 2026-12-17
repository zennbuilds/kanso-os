"""Native Settings page for cloud backup, encryption, schedule and file recovery."""
from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime
from itertools import groupby
from math import ceil
from time import monotonic, time
from pathlib import Path

import gi

gi.require_version('Adw', '1')
from gi.repository import Adw, GLib, Gtk, Pango

from backup_service import (
    HARD_EXCLUSIONS,
    PROVIDERS,
    SMART_EXCLUSIONS,
    default_folder_name,
    format_bytes,
    generate_recovery_kit_text,
    recently_limited,
)
from backup_snapshots import repository, snapshot_scope


def build(app, box, data):
    app.backup_stack = None
    app.navigation.set_visible(data['preferences'].get('engine') == 'restic')
    if data['preferences'].get('engine') == 'restic':
        _build_snapshot_page(app, box, data)
    elif not data['configured']:
        _build_setup_flow(app, box, data)
    else:
        _build_configured_page(app, box, data)


def _start_backup(app):
    """Trigger background backup without freezing Settings window."""
    app.notice('Backup started in the background…')
    def on_done(res):
        if app.page == 'backup':
            app.show_page('backup')
    def on_error(err):
        app.notice(str(err), error=True)
        if app.page == 'backup':
            app.show_page('backup')
    app.submit(app.backend.backup_run, on_done, on_error, busy=False)
    GLib.timeout_add(150, lambda: (app.show_page('backup'), GLib.SOURCE_REMOVE)[1])


def _provider_choices(app, card, data, compact=False):
    buttons = []

    def provider_row(parent, provider_id):
        provider = PROVIDERS[provider_id]
        if compact and data['configured'] and provider_id == data['provider']:
            return
        if compact and provider_id == 'drive' and not data['configured']:
            previous = data['previous_drive_setup']
            signed_in = data['signed_in_drive_remotes']
            if previous or signed_in:
                if previous:
                    subtitle = "Signed in · " + previous['folder_name']
                    button = app.button('Use this backup…', lambda: _confirm_attach_drive(app), suggested=True)
                elif len(signed_in) == 1:
                    subtitle = 'Signed in · Saved on this computer'
                    button = app.button('Use this account', lambda: app.change(
                        lambda: app.backend.backup_connect_existing(signed_in[0])), suggested=True)
                else:
                    subtitle = 'Signed in · Choose a saved account'
                    button = app.button('Choose account…', lambda: _prompt_existing_remote(
                        app, {**data, 'existing_remotes': signed_in}), suggested=True)
                app.row(parent, provider['name'], subtitle, button)
                buttons.append(button)
                return
        label = 'Sign in…' if provider['is_oauth'] else 'Connect…'
        button = app.button(label, lambda pid=provider_id: _prompt_provider_connect(app, data, pid))
        buttons.append(button)
        app.row(parent, provider['name'], provider['description'], button)

    for provider_id in ('drive', 'dropbox', 'onedrive'):
        provider_row(card, provider_id)
    more = app.advanced(card, 'More cloud providers', standalone=False) if compact else card
    for provider_id in ('box', 'pcloud', 'webdav', 'sftp', 's3', 'alias'):
        provider_row(more, provider_id)
    button = app.button('Select remote…', lambda: _prompt_existing_remote(app, data))
    buttons.append(button)
    app.row(more, 'Use an existing rclone remote', 'Connect storage already configured on this computer.', button)
    return buttons


def _build_snapshot_page(app, box, data):
    if not data['rclone_installed'] or not data['restic_installed']:
        app.row(app.section(box, 'Backup unavailable'), 'Install Restic and rclone',
                'Both packages are needed to use cloud backups.')
        return

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    clamp = Adw.Clamp(maximum_size=800, tightening_threshold=640)
    clamp.set_child(content)
    box.append(clamp)
    tabs = Gtk.Stack(hhomogeneous=False, vhomogeneous=False, hexpand=True)
    app.backup_stack = tabs
    content.append(tabs)
    panels = {}
    for row, key in app.page_rows.items():
        label = row.get_child().get_last_child().get_label()
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        panel.append(Gtk.Label(label=label, xalign=0, css_classes=['page-title']))
        tabs.add_named(panel, key)
        panels[key] = panel
    def remember_tab(stack, _property):
        key = stack.get_visible_child_name()
        app.backup_tab = key
        for row, name in app.page_rows.items():
            if key == name:
                app.navigation.select_row(row)
                break
        app.scroller.get_vadjustment().set_value(0)

    tabs.connect('notify::visible-child-name', remember_tab)
    tabs.set_visible_child_name(getattr(app, 'backup_tab', 'cloud'))
    remember_tab(tabs, None)

    full_controls = _build_full_backup(app, panels['full'], data, tabs)
    atomic_controls = _build_atomic_backups(app, panels['atomic'], data, tabs)
    cloud_controls = _build_cloud_storage(app, panels['cloud'], data)
    _build_recovery(app, panels['recover'], data, tabs)
    generation = app.generation

    def render(states):
        if app.generation != generation:
            return
        snapshot, atomic = states
        full_controls(snapshot, atomic['active'])
        atomic_controls(atomic, snapshot['active'])
        cloud_controls(snapshot['active'] or atomic['active'])

    def tick():
        if app.generation != generation:
            return GLib.SOURCE_REMOVE
        app.submit(app.backend.backup_transfer_state, render, busy=False)
        return GLib.SOURCE_CONTINUE

    render((data['snapshot_state'], data['atomic_state']))
    GLib.timeout_add(1000, tick)


def _build_full_backup(app, panel, data, tabs):
    prefs = data['preferences']
    card = app.section(panel, None)
    card.add_css_class('agent-status')
    status = data['snapshot_state']
    pending_until = 0.0
    action = app.button('Start backup', lambda: transfer(), suggested=True)
    title, description = _row_labels(app.row(card, 'Full backup', 'Encrypted snapshots for recovery.', action))
    figures = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7, margin_start=16, margin_end=16, margin_bottom=14)
    scan = Gtk.Label(xalign=0, wrap=True, css_classes=['detail'])
    processed = Gtk.Label(xalign=0, wrap=True, css_classes=['row-name'])
    progress = Gtk.ProgressBar()
    figures.append(scan)
    figures.append(progress)
    figures.append(processed)
    card.append(figures)

    scope = app.section(panel, 'What to back up')
    selected_scope = prefs.get('full_scope', 'home')
    scopes = ['home', 'system']
    scope_labels = ['Home', 'Home + system']
    if selected_scope == 'selected':
        scopes.insert(0, 'selected')
        scope_labels.insert(0, 'Existing selection')
    scope_choice = app.dropdown(scope_labels, scopes.index(selected_scope), lambda index: app.change(
        lambda: app.backend.backup_change(full_scope=scopes[index])))
    details = {
        'home': 'Your personal files, hidden folders, and app data.',
        'system': 'Your Home folder, Linux system files, and mounted boot partitions. '
                  'Reuses data already stored in this backup. Requires administrator access.',
        'selected': ', '.join(item['name'] for item in data['folders'] if item.get('enabled') and item.get('exists')),
    }
    app.row(scope, 'Backup scope', details[selected_scope], scope_choice)
    estimate = data.get('scope_estimate', 0)
    if estimate:
        app.row(scope, 'Estimated disk usage', format_bytes(estimate))
    if selected_scope == 'selected':
        app.row(scope, 'Exclusions', 'The existing folder filters still apply.')
    elif selected_scope == 'system':
        app.row(scope, 'Exclusions', 'Virtual filesystems, other mounted disks, and Backup’s own credentials.')
    else:
        app.row(scope, 'Exclusions', 'Separately mounted storage and Backup’s own credentials.')
    if data['configured'] and data['provider'] == 'drive':
        layout = prefs.get('snapshot_directory', 'Full backup')
        app.row(app.section(panel, 'Cloud folder'), layout, data['folder_name'],
                app.button('Open Google Drive ↗', lambda: _open_drive_folder(app, 'full')))

    def render(state, other_active):
        nonlocal status
        status = state
        active = state['active'] or monotonic() < pending_until
        phase = state.get('status', 'idle')
        if active and phase not in {'running', 'pausing'}:
            phase = 'starting'
        action_label, heading, detail = {
            'idle': ('Start backup', 'Ready to back up', 'Encrypted snapshots are saved to your cloud storage.'),
            'starting': ('Pause' if state.get('id') else 'Connecting…', 'Connecting', 'Opening the cloud repository.'),
            'running': ('Pause', 'Backing up your files', 'You can close this window while the backup runs.'),
            'pausing': ('Pausing…', 'Pausing backup', 'Wait for the upload to stop before restarting.'),
            'paused': ('Resume backup', 'Backup paused', 'Resume whenever you’re ready.'),
            'interrupted': ('Resume backup', 'Backup interrupted', 'The next run reuses data from the last checkpoint.'),
            'complete': ('Start backup', 'Backup complete', 'Your snapshot is ready to recover.'),
            'partial': ('Try again', 'Backup saved with missing files', ''),
            'failed': ('Resume backup', 'Backup stopped', ''),
        }.get(phase, ('Start backup', 'Full backup', 'Encrypted snapshots for recovery.'))
        if not data['configured']:
            action_label, heading, detail = 'Connect storage', 'Connect cloud storage', 'Choose where to keep your encrypted snapshots.'
        elif not state['ready']:
            action_label, heading, detail = 'Set password…', 'Protect your backup', 'Keep the recovery password somewhere you can reach from another device.'
        if state.get('error'):
            detail = state['error']
        if phase == 'running' and state.get('authorization_pending'):
            heading, detail = 'Waiting for administrator access', 'Approve access to read protected system files.'
        elif state['active'] and phase in {'starting', 'running'}:
            retry_in = ceil(state.get('retry_at', 0) - time())
            if retry_in > 0:
                heading, detail = 'Waiting for Google Drive', f'Drive limited requests. Retrying in {retry_in}s.'
            elif recently_limited(state):
                provider = 'Google Drive' if data['provider'] == 'drive' else 'Cloud storage'
                detail = f'{provider} asked Backup to slow down. Retrying automatically.'
            else:
                if phase == 'running' and time() - state.get('last_progress_at', time()) > 30:
                    detail = 'No recent transfer progress.'
                if data['provider'] == 'drive':
                    detail += ' Drive request pacing is on.'
        if state.get('last_completed'):
            completed = datetime.fromisoformat(state['last_completed']).astimezone().strftime('%x %H:%M')
            detail += f' Last complete backup {completed}.'
        title.set_text(heading)
        description.set_text(detail)
        _set_action(action, action_label)
        action.set_sensitive(not other_active and phase != 'pausing' and (phase != 'starting' or bool(state.get('id'))))
        scope.set_sensitive(not active and not other_active)

        found = state.get('scanned_bytes', state.get('total_bytes', 0))
        done = state.get('bytes_done', 0)
        estimate = state.get('estimated_bytes', 0)
        total_known = state.get('scan_finished', False)
        show = phase in {'running', 'pausing'} and not state.get('authorization_pending')
        figures.set_visible(show)
        if total_known:
            scan.set_text(f'Scan complete · {format_bytes(found)} found')
            progress.set_fraction(min(done / found, 1) if found else 0)
            percent = min(100, int(done * 100 / found)) if found else 0
            processed.set_text(f'{format_bytes(done)} of {format_bytes(found)} processed · {percent}%')
        else:
            fraction = min(found / estimate, 0.99) if estimate else 0
            estimate_text = f' · about {int(fraction * 100)}% of estimated disk usage' if estimate else ''
            scan.set_text(f'Scanning · {format_bytes(found)} found{estimate_text}')
            progress.set_fraction(fraction)
            processed.set_text(f'{format_bytes(done)} processed so far')
        progress.set_visible(show and (total_known or estimate > 0))

    def transfer():
        nonlocal pending_until
        if not data['configured']:
            tabs.set_visible_child_name('cloud')
        elif not status['ready']:
            _prompt_snapshot_password(app, data)
        elif status['active']:
            action.set_sensitive(False)
            app.submit(app.backend.backup_snapshot_pause, busy=False)
        else:
            pending_until = monotonic() + 3
            render(status, False)

            def failed(error):
                nonlocal pending_until
                pending_until = 0
                render(status, False)
                app.notice(str(error), error=True)

            app.submit(app.backend.backup_snapshot_start, error=failed, busy=False)

    return render


def _build_atomic_backups(app, panel, data, tabs):
    state = data['atomic_state']
    selected = data['preferences'].get('atomic_paths', [])
    pending_until = 0.0
    synced = False
    checked_at = 0.0
    checking = False
    generation = app.generation
    card = app.section(panel, None)
    action = app.button('Sync with cloud', lambda: transfer(), suggested=True)
    title, detail = _row_labels(app.row(card, 'Ready to sync', 'Choose files and folders to copy.', action))

    items = app.section(panel, 'Files and folders')
    picker = Gtk.MenuButton(label='Add files or folders…')
    choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=6,
                      margin_bottom=6, margin_start=6, margin_end=6)
    popover = Gtk.Popover()
    popover.set_child(choices)
    picker.set_popover(popover)
    for label, folders in [('Add files…', False), ('Add folders…', True)]:
        def choose(use_folders=folders):
            popover.popdown()
            _pick_atomic(app, selected, use_folders)
        choices.append(app.button(label, choose))
    count = f'{len(selected)} selected' if selected else 'No files or folders selected'
    app.row(items, 'Selection', count, picker)
    overview = app.button('See uploads', lambda: _show_atomic_uploads(app, selected))
    app.row(items, 'Uploads', 'Review the names and locations of your selected items.', overview)
    provider = PROVIDERS.get(data['provider'], {})
    if data['configured'] and provider.get('web_url'):
        callback = (lambda: _open_drive_folder(app, 'atomic')) if data['provider'] == 'drive' else (
            lambda: _open_url(provider['web_url']))
        app.row(items, 'Browse online', f"{data['folder_name']}/Atomic backups",
                app.button(f"Open {provider['name']} ↗", callback))

    def render(record, other_active):
        nonlocal state, synced, checked_at, pending_until
        new_job = record.get('id') and record['id'] != state.get('id')
        if new_job:
            pending_until = 0
        if not record['active'] and (state['active'] or (new_job and record.get('status') == 'complete')):
            synced = False
            checked_at = 0
        state = record
        phase = record.get('status')
        active = record['active'] or monotonic() < pending_until
        current = record.get('item', '')
        heading, message, label = {
            'running': ('Syncing with cloud', f"{record.get('done', 0)} of {record.get('total', len(selected))} finished · {current}", 'Pause'),
            'pausing': ('Pausing sync', 'Waiting for the transfer to stop.', 'Pausing…'),
            'paused': ('Sync paused', 'Completed copies stay available in the cloud.', 'Resume sync'),
            'interrupted': ('Sync interrupted', 'Resume when you’re ready.', 'Resume sync'),
            'failed': ('Sync stopped', record.get('error', '') or 'Try again when online.', 'Retry sync'),
        }.get(phase, ('Ready to sync', 'These copies are readable in your cloud storage.', 'Sync with cloud'))
        if record['active'] and phase == 'running':
            retry_in = ceil(record.get('retry_at', 0) - time())
            if retry_in > 0:
                heading, message = 'Waiting for Google Drive', f'{message} · Retrying in {retry_in}s'
            elif recently_limited(record):
                provider = 'Google Drive' if data['provider'] == 'drive' else 'cloud storage'
                heading, message = f'Waiting for {provider}', f'{message} · Retrying after a rate limit.'
            elif data['provider'] == 'drive':
                message += ' · Drive request pacing is on'
        up_to_date = synced and not active
        if up_to_date:
            item_count = f"{len(selected)} {'item' if len(selected) == 1 else 'items'}"
            heading, message, label = 'Up to date', f'{item_count} available in cloud storage.', 'Synced'
            action.remove_css_class('suggested-action')
        elif not data['configured']:
            label = 'Connect storage'
        elif not selected:
            message = 'Choose files or folders to copy.'
        if not up_to_date:
            action.add_css_class('suggested-action')
        title.set_text(heading)
        detail.set_text(message)
        _set_action(action, label)
        action.set_sensitive(not up_to_date and not other_active and phase != 'pausing'
                             and (not active or record['active']) and (bool(selected) or not data['configured']))
        picker.set_sensitive(not active and not other_active)
        overview.set_sensitive(bool(selected) and not active and not other_active)
        check_sync(other_active)

    def check_sync(other_active):
        nonlocal checked_at, checking
        if (checking or not data['configured'] or not selected or state['active'] or other_active
                or tabs.get_visible_child_name() != 'atomic' or (checked_at and monotonic() < checked_at + 20)):
            return
        checking = True
        checked_at = monotonic()

        def checked(value):
            nonlocal checking, synced
            checking = False
            if generation == app.generation:
                synced = value
                render(state, other_active)

        app.submit(app.backend.backup_atomic_synced, checked, lambda _: checked(False), busy=False)

    def transfer():
        nonlocal pending_until
        if not data['configured']:
            tabs.set_visible_child_name('cloud')
            return
        if state['active']:
            action.set_sensitive(False)
            app.submit(app.backend.backup_atomic_pause, busy=False)
            return

        def start(dialog):
            nonlocal pending_until
            dialog.destroy()
            pending_until = monotonic() + 3
            render(state, False)

            def failed(error):
                nonlocal pending_until
                pending_until = 0
                render(state, False)
                app.notice(str(error), error=True)

            app.submit(app.backend.backup_atomic_start, error=failed, busy=False)

        app.dialog('Sync selected items?', 'Sync with cloud', [], start,
                   'Anyone with access to this cloud folder can open these copies.')

    return render


def _show_atomic_uploads(app, selected):
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                                max_content_height=430, child=panel)
    current = list(selected)
    heading = Gtk.Label(label='Uploads', xalign=0, css_classes=['page-title'])
    retention = Gtk.Label(label='Removing an item from this list leaves any uploaded copy in cloud storage.',
                          xalign=0, wrap=True, css_classes=['detail'])
    dialog = app.dialog('Uploads', 'Done', [heading, retention, scroll], lambda window: window.destroy())
    dialog.set_default_size(580, -1)
    dialog.get_widget_for_response(Gtk.ResponseType.CANCEL).hide()

    def populate():
        while child := panel.get_first_child():
            panel.remove(child)
        card = app.section(panel, None)
        if not current:
            app.row(card, 'No selected items')
        for value in current:
            path = Path(value)

            def remove(old=value):
                remaining = [item for item in current if item != old]
                card.set_sensitive(False)

                def changed(_):
                    current[:] = remaining
                    populate()
                    app.show_page('backup', preserve_scroll=True)

                def failed(error):
                    card.set_sensitive(True)
                    app.notice(str(error), error=True)

                app.change(lambda: app.backend.backup_change(atomic_paths=remaining),
                           callback=changed, on_error=failed)

            app.row(card, path.name, str(path.parent), app.button('Remove', remove))

    populate()


def _open_drive_folder(app, section):
    button = getattr(app, '_trigger_widget', None)
    if button is not None:
        button.set_sensitive(False)
    retry_notices = {
        'quota': 'Google Drive is limiting requests. Retrying…',
        'timeout': 'Google Drive is taking longer than usual. Retrying…',
    }

    def cleanup():
        if button is not None:
            button.set_sensitive(True)
        if app.message.get_text() in retry_notices.values():
            app.message.set_visible(False)

    def opened(url):
        cleanup()
        _open_url(url)

    def failed(error):
        cleanup()
        app.notice(str(error), error=True)

    def on_retry(reason):
        GLib.idle_add(app.notice, retry_notices[reason])

    app.submit(lambda: app.backend.backup_drive_folder_url(section, on_retry), opened, failed)


def _build_cloud_storage(app, panel, data):
    edits = []
    if data['configured']:
        provider = PROVIDERS.get(data['provider'], {})
        connection = app.section(panel, 'Connected storage')
        disconnect = app.button('Disconnect…', lambda: _prompt_disconnect(app, provider))
        status = 'Signed in' if provider.get('is_oauth') else 'Connected'
        if data['account_email']:
            status += f" · {data['account_email']}"
        app.row(connection, provider.get('name', 'Cloud storage'), status, disconnect)
        rename = app.button('Change folder…', lambda: _prompt_cloud_folder(app, data))
        app.row(connection, 'Backup location', data['folder_name'], rename)
        edits.extend([disconnect, rename])
    chooser = app.section(panel, 'Change provider' if data['configured'] else 'Choose cloud storage')
    edits.extend(_provider_choices(app, chooser, data, compact=True))
    activity = Gtk.Label(xalign=0, wrap=True, css_classes=['detail'],
                         label='Pause the current upload to change cloud storage.')
    panel.append(activity)

    def render(active):
        activity.set_visible(active)
        for button in edits:
            button.set_sensitive(not active)

    return render


def _build_recovery(app, panel, data, tabs):
    if not data['configured']:
        app.row(app.section(panel, None), 'Find your cloud backup', 'Connect the account where your snapshots are stored.',
                app.button('Connect storage', lambda: tabs.set_visible_child_name('cloud'), suggested=True))
        return
    if not data['snapshot_state']['ready']:
        app.row(app.section(panel, None), 'Unlock a backup', 'Open the version history for an encrypted backup.',
                app.button('Unlock backup…', lambda: _prompt_snapshot_password(app, data, existing=True), suggested=True))
        return

    card = app.section(panel, 'Recovery settings')
    app.row(card, 'Recovery password', 'Check the copy you saved for recovery.',
            app.button('Check password…', lambda: _prompt_snapshot_password_check(app)))
    app.row(card, 'Another cloud folder', 'Open the version history for another backup on this account.',
            app.button('Unlock backup…', lambda: _prompt_snapshot_password(app, data, existing=True)))
    _build_version_history(app, panel, data, tabs)


def _build_version_history(app, panel, data, tabs):
    location = repository(data['preferences'])
    generation = app.generation
    loading = False
    last_loaded = None
    versions = []
    limit = 20
    refresh = app.button('Refresh', lambda: load())
    refresh.add_css_class('flat')
    header = Gtk.Box(spacing=12)
    header.append(Gtk.Label(label='Version history', xalign=0, hexpand=True, css_classes=['section-title']))
    refresh.set_valign(Gtk.Align.CENTER)
    header.append(refresh)
    panel.append(header)

    message = Gtk.Label(xalign=0, wrap=True, css_classes=['detail'], visible=False)
    panel.append(message)
    rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    panel.append(rows)
    older = app.button('Show older versions', lambda: show_older())
    older.add_css_class('flat')
    older.set_halign(Gtk.Align.START)
    older.set_visible(False)
    panel.append(older)

    def show_message(text):
        message.set_label(text)
        message.set_visible(bool(text))

    def render():
        while rows.get_first_child():
            rows.remove(rows.get_first_child())
        for day, entries in groupby(versions[:limit], key=lambda version: version[0].date()):
            card = app.section(rows, day.strftime('%A, %d %B %Y'))
            for when, item in entries:
                scope = {'home': 'Home', 'system': 'Home + system', 'selected': 'Selected folders'}[snapshot_scope(item)]
                detail = [item.get('hostname', '')]
                summary = item.get('summary') or {}
                if 'total_bytes_processed' in summary:
                    detail.append(f"{format_bytes(summary['total_bytes_processed'])} in snapshot")
                if 'data_added_packed' in summary:
                    detail.append(f"{format_bytes(summary['data_added_packed'])} newly stored")
                button = app.button('Restore…', lambda version=item, timestamp=when, name=scope:
                                    _prompt_snapshot_restore(app, version['id'], location, timestamp, name))
                app.row(card, f'{when:%H:%M:%S} · {scope}', ' · '.join(filter(None, detail)), button)
        older.set_visible(limit < len(versions))

    def show_older():
        nonlocal limit
        limit += 20
        render()

    def load():
        nonlocal loading
        if loading:
            return
        loading = True
        refresh.set_sensitive(False)
        if not versions:
            show_message('Loading versions…')

        def finish():
            nonlocal loading
            loading = False
            refresh.set_sensitive(True)
            return app.generation == generation

        def loaded(items):
            nonlocal last_loaded, versions
            if not finish():
                return
            last_loaded = monotonic()
            versions = [(datetime.fromisoformat(item['time']).astimezone(), item) for item in items]
            render()
            show_message('' if versions else 'Start a Full backup to create the first version.')

        def failed(error):
            if finish():
                show_message(str(error))

        app.submit(app.backend.backup_snapshot_list, loaded, failed, busy=False)

    def entered(*_):
        if tabs.get_visible_child_name() == 'recover' and (last_loaded is None or monotonic() - last_loaded > 15):
            load()

    tabs.connect('notify::visible-child-name', entered)
    entered()


def _row_labels(row):
    labels = row.get_first_child()
    return labels.get_first_child(), labels.get_last_child()


def _set_action(button, text):
    button.set_label(text)
    button.update_property([Gtk.AccessibleProperty.LABEL], [text])


def _pick_atomic(app, selected, folders):
    action = Gtk.FileChooserAction.SELECT_FOLDER if folders else Gtk.FileChooserAction.OPEN
    chooser = Gtk.FileChooserNative.new('Add folders' if folders else 'Add files', app.window, action, 'Add', 'Cancel')
    chooser.set_select_multiple(True)

    def response(dialog, result):
        if result == Gtk.ResponseType.ACCEPT:
            files = dialog.get_files()
            paths = [files.get_item(index).get_path() for index in range(files.get_n_items())]
            updated = list(dict.fromkeys([*selected, *(path for path in paths if path)]))
            app.change(lambda: app.backend.backup_change(atomic_paths=updated))
        dialog.destroy()

    chooser.connect('response', response)
    chooser.show()


def _prompt_cloud_folder(app, data):
    folder = Gtk.Entry(text=data['folder_name'], placeholder_text='Backup folder name', max_length=96)
    date = datetime.now().date().isoformat()
    append_date = Gtk.CheckButton(label=f'Append date ({date})')

    def save(dialog):
        name = folder.get_text().strip()
        if not name:
            return
        if append_date.get_active():
            name = f'{name} {date}'
        dialog.destroy()
        app.change(lambda: app.backend.backup_set_cloud_folder(name))

    app.dialog('Choose a backup location', 'Use folder', [folder, append_date], save,
               'New uploads will use this folder. Recover lets you open snapshots from your previous location.')


def _confirm_attach_drive(app):
    def connect(dialog):
        dialog.destroy()
        app.change(app.backend.backup_attach_drive_setup)

    app.dialog('Continue your Google Drive backup', 'Connect backup', [], connect,
               'Use the cloud connection and password saved on this computer. You can start or resume uploading from Backup when you are ready.')


def _prompt_snapshot_password(app, data, existing=False):
    folder = Gtk.Entry(text=data['folder_name'], placeholder_text='Cloud folder name')
    password = Gtk.PasswordEntry(placeholder_text='Backup password', show_peek_icon=True)
    repeat = Gtk.PasswordEntry(placeholder_text='Repeat backup password', show_peek_icon=True)
    saved = Gtk.CheckButton(label='I saved the password somewhere I can reach from another device')
    date = datetime.now().date().isoformat()
    append_date = Gtk.CheckButton(label=f'Append date ({date})')

    def save(dialog):
        secret = password.get_text()
        name = folder.get_text().strip()
        if not name or not secret or (not existing and (secret != repeat.get_text() or not saved.get_active())):
            dialog.get_widget_for_response(Gtk.ResponseType.ACCEPT).set_sensitive(False)
            return
        if not existing and append_date.get_active():
            name = f'{name} {date}'
        dialog.destroy()
        app.change(lambda: app.backend.backup_snapshot_password(secret, folder=name, existing=existing))

    fields = [Gtk.Label(label='Cloud folder name', xalign=0), folder, password]
    if not existing:
        fields.extend([append_date, repeat, saved])
    dialog = app.dialog('Unlock backup' if existing else 'Set backup password',
                        'Unlock' if existing else 'Save password', fields, save,
                        'Enter the cloud folder and password used on your previous computer.' if existing else
                        'Choose a strong password of at least 12 characters. Saving it leaves the backup ready to start.')
    if dialog is not None:
        confirm = dialog.get_widget_for_response(Gtk.ResponseType.ACCEPT)
        if confirm is not None:
            def update(*_):
                secret = password.get_text()
                valid = bool(folder.get_text().strip()) and (bool(secret) if existing else
                        len(secret) >= 12 and secret == repeat.get_text() and saved.get_active())
                confirm.set_sensitive(valid)
            for widget in (folder, password, repeat):
                widget.connect('changed', update)
            saved.connect('toggled', update)
            update()


def _prompt_snapshot_password_check(app):
    entry = Gtk.PasswordEntry(placeholder_text='Backup password', show_peek_icon=True)

    def check(dialog):
        secret = entry.get_text()
        dialog.destroy()
        def checked(matches):
            app.notice('Password matches.' if matches else 'This password differs from the saved backup password.',
                       error=not matches)
        app.submit(lambda: app.backend.backup_snapshot_check_password(secret), checked)

    app.dialog('Check backup password', 'Check password', [entry], check,
               'Enter the copy you saved for recovery.')


def _prompt_snapshot_restore(app, snapshot, location, when, scope):
    def restore(dialog):
        dialog.destroy()
        app.notice('Restoring files in the background…')
        app.submit(lambda: app.backend.backup_snapshot_restore(snapshot, location=location),
                   lambda path: app.notice(f'Restored and verified files in {path}.'), busy=False)

    app.dialog('Restore this version?', 'Restore files', [], restore,
               f'{scope} · {when:%d %B %Y at %H:%M:%S}\n'
               'Files will be downloaded and verified in a new folder under Restored files.')


def _build_setup_flow(app, box, data):
    """3-step guided first run setup flow."""
    prefs = data['preferences']
    intro = Gtk.Label(label='Set up your cloud backup in three simple steps.', xalign=0)
    intro.add_css_class('detail')
    box.append(intro)

    # Restore from existing backup entry point
    app.row(
        box,
        'Restore from existing cloud backup',
        'Already have an existing backup on another computer or previous installation? Restore your files here.',
        app.button('Restore backup…', lambda: _prompt_restore_existing_flow(app, data)),
    )

    # Step 1: Provider selection
    step1 = app.section(box, 'Step 1: Choose cloud storage')
    app.row(
        step1,
        'Where do you want to back up your files?',
        'Choose a provider below to sign in or connect. Files can be kept private with end-to-end encryption.',
    )

    _provider_choices(app, step1, data)

    # Step 2: Destination Folder & Encryption Defaults
    step2 = app.section(box, 'Step 2: Cloud destination & encryption')
    cur_folder = prefs.get('folder_name') or default_folder_name()

    def edit_folder_name():
        entry = Gtk.Entry(text=cur_folder, max_length=64)

        def save(dialog):
            val = entry.get_text().strip() or default_folder_name()
            dialog.destroy()
            app.change(lambda: app.backend.backup_change(folder_name=val))

        app.dialog(
            'Backup folder name',
            'Save',
            [entry],
            save,
            'Files will be stored in this folder on your cloud storage.',
        )

    app.row(
        step2,
        'Cloud folder name',
        cur_folder,
        app.button('Change name…', edit_folder_name),
    )

    app.row(
        step2,
        'Encrypt folders by default',
        'End-to-end encryption scrambles filenames and contents before uploading. Files cannot be browsed on the cloud website.',
        app.toggle(
            prefs.get('encrypt_new_folders', False),
            lambda val: app.change(lambda: app.backend.backup_change(encrypt_new_folders=val)),
        ),
    )

    # Step 3: Review folders
    step3 = app.section(box, 'Step 3: Folders to back up')
    total_str = data.get('total_size_str', '0 B')
    app.row(
        step3,
        'Selected files for backup',
        f'Estimated total size: {total_str}. You can customize individual folders anytime.',
    )

    for f in data.get('folders', []):
        if not f.get('exists', False):
            continue
        f_id = f['id']
        f_name = f['name']
        f_path = f.get('resolved_path') or f.get('path', '')
        f_size = f.get('size_str', '')
        f_enabled = f.get('enabled', True)
        is_custom = f_id.startswith('custom_')

        ctl_box = Gtk.Box(spacing=10)

        if is_custom:
            del_btn = Gtk.Button.new_from_icon_name('edit-delete-symbolic')
            del_btn.add_css_class('flat')
            del_btn.set_tooltip_text('Remove this custom folder')
            del_btn.update_property([Gtk.AccessibleProperty.LABEL], ['Remove folder'])

            def on_delete_custom(fid=f_id):
                folders = [dict(x) for x in data['folders'] if x['id'] != fid]
                app.change(lambda: app.backend.backup_change(folders=folders))

            del_btn.connect('clicked', lambda *_, cb=on_delete_custom: cb())
            ctl_box.append(del_btn)

        def make_toggle(fid=f_id, enabled=f_enabled):
            def on_toggled(active):
                folders = [dict(x) for x in data['folders']]
                for item in folders:
                    if item['id'] == fid:
                        item['enabled'] = active
                app.change(lambda: app.backend.backup_change(folders=folders))
            return on_toggled

        ctl_box.append(app.toggle(f_enabled, make_toggle()))

        app.row(
            step3,
            f_name,
            f"{f_path} · {f_size}",
            ctl_box,
        )

    app.row(
        step3,
        'Add folder…',
        'Choose an additional directory to mirror to your cloud backup.',
        app.button('Add folder…', lambda: _prompt_add_folder(app, data)),
    )


def _build_configured_page(app, box, data):
    """Main configured backup page."""
    prefs = data['preferences']
    state = data.get('state', {})
    quota = data.get('quota')
    remote_name = data.get('remote_name', '')
    provider_id = data.get('provider', '')
    provider_info = PROVIDERS.get(provider_id, {})
    folder_name = data.get('folder_name', '') or default_folder_name()
    status_state = state.get('status', 'idle')

    # Top Status Card
    status_card = app.section(box, None)
    status_card.add_css_class('agent-status')

    if status_state == 'running':
        st_title = f"Backing up: {state.get('folder_name', 'Files')}"
        pct = state.get('progress', 0.0)
        speed = state.get('speed', '')
        eta = state.get('eta', '')
        detail = f"{pct}% complete" + (f" · {speed}" if speed else "") + (f" · ETA {eta}" if eta else "")
        if state.get('current_file'):
            detail += f"\nFile: {state.get('current_file')}"
        app.row(
            status_card,
            st_title,
            detail,
            app.button('Cancel', lambda: app.change(app.backend.backup_cancel)),
        )
        bar = Gtk.ProgressBar(fraction=pct / 100.0)
        bar.set_margin_start(18)
        bar.set_margin_end(18)
        bar.set_margin_bottom(12)
        status_card.append(bar)

        # Poll status periodically while running
        generation = app.generation
        def poll():
            if app.generation != generation or app.page != 'backup' or not app.window:
                return GLib.SOURCE_REMOVE
            app.show_page('backup')
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(1500, poll)

    elif status_state == 'failed':
        err_msg = state.get('error') or state.get('summary') or 'Unknown error'
        app.row(
            status_card,
            'Backup encountered an issue',
            err_msg,
            app.button('Retry now', lambda: _start_backup(app), suggested=True),
        )
    elif status_state == 'success' and state.get('last_run'):
        dt = datetime.fromisoformat(state['last_run']).astimezone()
        app.row(
            status_card,
            'Up to date',
            f"Last backed up {dt.strftime('%d %B, %H:%M')}\n{state.get('summary', '')}",
            app.button('Back up now', lambda: _start_backup(app), suggested=True),
        )
    else:
        app.row(
            status_card,
            'Ready to back up',
            f'Files will be mirrored to {folder_name} in your cloud storage.',
            app.button('Back up now', lambda: _start_backup(app), suggested=True),
        )

    # Storage Quota Bar
    if quota:
        q_row = app.row(
            status_card,
            'Storage space',
            f"{quota['used_str']} used of {quota['total_str']} ({quota['free_str']} free)",
        )
        q_bar = Gtk.ProgressBar(fraction=quota['percent'] / 100.0)
        q_bar.set_margin_start(18)
        q_bar.set_margin_end(18)
        q_bar.set_margin_bottom(12)
        status_card.append(q_bar)

    # Destination Section
    dest_card = app.section(box, 'Destination')
    remote_val = data.get('remote_name', '').strip().rstrip(':')
    account_str = (data.get('account_email') or '').strip()
    if account_str.lower() in (remote_val.lower(), data.get('remote_name', '').lower()):
        account_str = ''
    status_label = f"Connected as {account_str}" if account_str else "Connected"
    prov_name = provider_info.get('name', 'Cloud storage')
    app.row(
        dest_card,
        prov_name,
        status_label,
        app.button('Disconnect…', lambda: _prompt_disconnect(app, provider_info)),
    )

    def rename_folder():
        entry = Gtk.Entry(text=folder_name, max_length=64)
        move_check = Gtk.CheckButton(label='Move existing cloud files to new folder name', active=True)

        def save(dialog):
            new_name = entry.get_text().strip()
            move_val = move_check.get_active()
            dialog.destroy()
            if new_name and new_name != folder_name:
                app.change(lambda: app.backend.backup_rename_folder(new_name, move_val))

        app.dialog(
            'Change backup folder name',
            'Save',
            [entry, move_check],
            save,
            'Your backups will be stored under this top-level folder in the cloud.',
        )

    app.row(
        dest_card,
        'Backup folder name',
        folder_name,
        app.button('Rename folder…', rename_folder),
    )

    if provider_info.get('web_url'):
        web_url = provider_info['web_url']
        app.row(
            dest_card,
            'Browse cloud storage',
            f"Open {prov_name} in your default web browser to view backed-up files.",
            app.button('Open in browser', lambda: _open_url(web_url)),
        )

    # Folders Section
    folders_card = app.section(box, 'Folders')
    for f in data.get('folders', []):
        if not f.get('exists', False):
            continue
        f_id = f['id']
        f_name = f['name']
        f_path = f.get('resolved_path') or f.get('path', '')
        f_size = f.get('size_str', '')
        f_enabled = f.get('enabled', True)
        f_enc = f.get('encrypt', False)
        is_ssh = (f_id == 'ssh')

        status_txt = "Encrypted" if f_enc else "Browsable online"
        detail = f"{f_path} · {f_size} · {status_txt}"

        # Control box: Lock button (encrypt) + Toggle (enable)
        ctl_box = Gtk.Box(spacing=10)
        lock_btn = Gtk.Button.new_from_icon_name('changes-prevent-symbolic' if f_enc else 'changes-allow-symbolic')
        lock_btn.set_tooltip_text('Encrypted (click to change)' if f_enc else 'Encrypt this folder')
        lock_btn.update_property([Gtk.AccessibleProperty.LABEL], ['Encrypt this folder'])
        if f_enc:
            lock_btn.add_css_class('suggested-action')

        def on_toggle_lock(fid=f_id, currently_enc=f_enc, name=f_name, ssh=is_ssh):
            if ssh and currently_enc:
                app.notice('SSH keys must remain end-to-end encrypted for security.', error=True)
                return
            _prompt_toggle_encryption(app, data, fid, name, currently_enc)

        lock_btn.connect('clicked', lambda *_, cb=on_toggle_lock: cb())
        ctl_box.append(lock_btn)

        is_custom = f_id.startswith('custom_')
        if is_custom:
            del_btn = Gtk.Button.new_from_icon_name('edit-delete-symbolic')
            del_btn.add_css_class('flat')
            del_btn.set_tooltip_text('Remove this custom folder')
            del_btn.update_property([Gtk.AccessibleProperty.LABEL], ['Remove folder'])

            def on_delete_custom(fid=f_id):
                folders = [dict(x) for x in data['folders'] if x['id'] != fid]
                app.change(lambda: app.backend.backup_change(folders=folders))

            del_btn.connect('clicked', lambda *_, cb=on_delete_custom: cb())
            ctl_box.append(del_btn)

        def make_folder_toggle(fid=f_id):
            def toggled(active):
                folders = [dict(x) for x in data['folders']]
                for item in folders:
                    if item['id'] == fid:
                        item['enabled'] = active
                app.change(lambda: app.backend.backup_change(folders=folders))
            return toggled

        ctl_box.append(app.toggle(f_enabled, make_folder_toggle()))
        app.row(folders_card, f_name, detail, ctl_box)

    app.row(
        folders_card,
        'Add folder…',
        'Choose an additional directory to mirror to your cloud backup.',
        app.button('Add folder…', lambda: _prompt_add_folder(app, data)),
    )

    # Schedule Section
    sched_card = app.section(box, 'Schedule')
    schedules = ['off', 'hourly', 'daily']
    sched_labels = ['Off (Manual only)', 'Hourly', 'Daily (Recommended)']
    current_sched = prefs.get('schedule', 'daily')
    sched_idx = schedules.index(current_sched) if current_sched in schedules else 2

    app.row(
        sched_card,
        'Back up automatically',
        'Missed backups catch up automatically when your computer wakes, at idle system priority.',
        app.dropdown(
            sched_labels,
            sched_idx,
            lambda idx: app.change(lambda: app.backend.backup_change(schedule=schedules[idx])),
        ),
    )

    if data.get('has_battery'):
        app.row(
            sched_card,
            'Only when connected to power',
            'Pause automatic background backups while running on battery power.',
            app.toggle(
                prefs.get('only_on_ac', True),
                lambda val: app.change(lambda: app.backend.backup_change(only_on_ac=val)),
            ),
        )

    # Exclusions Section
    excl_card = app.section(box, 'Smart rules & exclusions')
    app.row(
        excl_card,
        'Developer & temporary build exclusions',
        'Automatically exclude node_modules, .venv, target, build outputs, disk images and system caches.',
        app.toggle(
            prefs.get('smart_exclusions', True),
            lambda val: app.change(lambda: app.backend.backup_change(smart_exclusions=val)),
        ),
    )

    app.row(
        excl_card,
        'Review active rules',
        'Inspect built-in exclusion rules and add your own custom file patterns.',
        app.button('Show rules…', lambda: _prompt_show_rules(app, data)),
    )

    # Security & Recovery Section
    sec_card = app.section(box, 'Security & file recovery')
    app.row(
        sec_card,
        'How your backup is protected',
        'Encrypted credentials, drive.file minimal scopes, sensitive credential exclusions, and local password storage.',
        app.button('Learn more…', lambda: _show_security_dialog(app)),
    )

    app.row(
        sec_card,
        'Encryption & recovery kit',
        'View your encryption recovery key or export a Recovery Kit file to keep in a secure location.',
        app.button('Recovery kit…', lambda: _prompt_recovery_kit(app, data)),
    )

    retentions = [30, 90, 365, 0]
    ret_labels = ['Keep for 30 days', 'Keep for 90 days (Default)', 'Keep for 1 year', 'Keep forever']
    cur_ret = prefs.get('retention_days', 90)
    ret_idx = retentions.index(cur_ret) if cur_ret in retentions else 1

    app.row(
        sec_card,
        'Retention of previous versions',
        'Changed and deleted files are moved to previous versions and pruned automatically after the chosen period.',
        app.dropdown(
            ret_labels,
            ret_idx,
            lambda idx: app.change(lambda: app.backend.backup_change(retention_days=retentions[idx])),
        ),
    )

    # Restore action
    app.row(
        sec_card,
        'Restore files from backup',
        'Restore personal folders or previous versions into ~/Restored files/ without overwriting local files.',
        app.button('Restore files…', lambda: _prompt_restore(app, data)),
    )


def _prompt_provider_connect(app, data, provider_id: str):
    """Show Safe Sign-in Sheet or configuration form."""
    p = PROVIDERS[provider_id]
    if p['is_oauth']:
        _show_oauth_safe_sheet(app, data, provider_id)
    elif provider_id in ('webdav', 'sftp', 's3', 'alias'):
        _show_form_connect_dialog(app, data, provider_id)


def _show_oauth_safe_sheet(app, data, provider_id: str):
    provider = PROVIDERS[provider_id]['name']
    account = 'Google' if provider_id == 'drive' else provider
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    title = f'Sign in to {provider}'
    panel.append(Gtk.Label(label=title, xalign=0, css_classes=['page-title']))
    card = app.section(panel, None)
    app.row(card, 'Continue in your browser',
            f'Enter your password on {account}’s website. When asked, allow rclone to connect.')
    if provider_id == 'drive':
        app.row(card, 'Access to your backups',
                'Google Drive grants access to files created through this connection.')
    app.row(card, 'Saved on this computer',
            f'Backup encrypts the authorization. You can revoke access in your {account} account.')

    advanced = app.advanced(panel, 'Use your own OAuth credentials')
    explanation = ('A Google OAuth client gives you a separate API quota. Create a desktop app client, '
                   'then enter its ID and secret here.' if provider_id == 'drive' else
                   f'Enter the credentials for a desktop app registered with {provider}.')
    app.row(advanced, 'OAuth client', explanation)
    id_entry = Gtk.Entry(placeholder_text='Client ID')
    secret_entry = Gtk.PasswordEntry(placeholder_text='Client secret', show_peek_icon=True)
    app.row(advanced, 'Client ID', control=id_entry)
    app.row(advanced, 'Client secret', control=secret_entry)
    if provider_id == 'drive':
        app.row(advanced, 'Google Cloud', control=app.button('Create an OAuth client ↗', lambda: _open_url(
            'https://rclone.org/drive/#making-your-own-client-id')))

    def connect(dialog):
        client_id = id_entry.get_text().strip()
        client_secret = secret_entry.get_text().strip()
        credentials = {'client_id': client_id, 'client_secret': client_secret} if client_id else {}
        dialog.destroy()
        app.notice(f'Waiting for {provider} sign-in in your browser…')
        app.change(lambda: app.backend.backup_connect_provider(provider_id, options=credentials))

    dialog = app.dialog(title, f'Continue to {provider}', [panel], connect)
    dialog.set_default_size(540, -1)
    confirm = dialog.get_widget_for_response(Gtk.ResponseType.ACCEPT)
    for entry in (id_entry, secret_entry):
        entry.connect('changed', lambda *_: confirm.set_sensitive(
            bool(id_entry.get_text().strip()) == bool(secret_entry.get_text().strip())))


def _show_form_connect_dialog(app, data, provider_id: str):
    """Connection form for WebDAV, SFTP, S3, or Local storage."""
    p = PROVIDERS[provider_id]
    fields = []
    entries = {}

    if provider_id == 'alias':
        e_path = Gtk.Entry(placeholder_text='/path/to/local/backup/folder')
        fields.append(Gtk.Label(label='Target Directory Path:', xalign=0))
        fields.append(e_path)
        entries['remote'] = e_path

    elif provider_id == 'webdav':
        e_url = Gtk.Entry(placeholder_text='https://cloud.example.com/remote.php/dav/files/user/')
        e_user = Gtk.Entry(placeholder_text='Username')
        e_pass = Gtk.PasswordEntry(placeholder_text='App Password')
        e_pass.set_show_peek_icon(True)
        fields.extend([
            Gtk.Label(label='WebDAV / Nextcloud Server URL:', xalign=0), e_url,
            Gtk.Label(label='Username:', xalign=0), e_user,
            Gtk.Label(label='App Password:', xalign=0), e_pass,
        ])
        entries['url'] = e_url
        entries['user'] = e_user
        entries['pass'] = e_pass
        entries['vendor'] = 'nextcloud'

    elif provider_id == 'sftp':
        e_host = Gtk.Entry(placeholder_text='nas.local or 192.168.1.100')
        e_user = Gtk.Entry(placeholder_text='Username')
        e_port = Gtk.Entry(text='22')
        e_pass = Gtk.PasswordEntry(placeholder_text='Password (or leave blank if using key)')
        fields.extend([
            Gtk.Label(label='Host / IP:', xalign=0), e_host,
            Gtk.Label(label='Port:', xalign=0), e_port,
            Gtk.Label(label='Username:', xalign=0), e_user,
            Gtk.Label(label='Password:', xalign=0), e_pass,
        ])
        entries['host'] = e_host
        entries['port'] = e_port
        entries['user'] = e_user
        entries['pass'] = e_pass

    elif provider_id == 's3':
        e_end = Gtk.Entry(placeholder_text='s3.amazonaws.com or custom endpoint')
        e_key = Gtk.Entry(placeholder_text='Access Key ID')
        e_sec = Gtk.PasswordEntry(placeholder_text='Secret Access Key')
        fields.extend([
            Gtk.Label(label='S3 Endpoint:', xalign=0), e_end,
            Gtk.Label(label='Access Key ID:', xalign=0), e_key,
            Gtk.Label(label='Secret Access Key:', xalign=0), e_sec,
        ])
        entries['endpoint'] = e_end
        entries['access_key_id'] = e_key
        entries['secret_access_key'] = e_sec

    def save(dialog):
        opts = {}
        for k, widget in entries.items():
            if isinstance(widget, str):
                opts[k] = widget
            else:
                opts[k] = widget.get_text().strip()
        dialog.destroy()
        app.change(lambda: app.backend.backup_connect_provider(provider_id, options=opts))

    app.dialog(f"Connect to {p['name']}", 'Connect', fields, save, p['description'])


def _prompt_existing_remote(app, data):
    """Choose an already configured rclone remote or enter a remote name."""
    remotes = data.get('existing_remotes', [])
    if remotes:
        drop = Gtk.DropDown.new_from_strings(remotes)

        def save(dialog):
            idx = drop.get_selected()
            dialog.destroy()
            if 0 <= idx < len(remotes):
                app.change(lambda: app.backend.backup_connect_existing(remotes[idx]))

        app.dialog(
            'Select existing remote',
            'Connect',
            [Gtk.Label(label='Choose an existing rclone remote:', xalign=0), drop],
            save,
            'Connect an existing storage remote from your rclone configuration.',
        )
    else:
        entry = Gtk.Entry(placeholder_text='Remote name (e.g. my-sftp)')

        def save_manual(dialog):
            val = entry.get_text().strip().rstrip(':')
            dialog.destroy()
            if val:
                app.change(lambda: app.backend.backup_connect_existing(val))
            else:
                app.notice('Please enter a remote name.', error=True)

        app.dialog(
            'Use an existing rclone remote',
            'Connect',
            [Gtk.Label(label='Enter the name of your configured rclone remote:', xalign=0), entry],
            save_manual,
            'Enter the name of an existing remote configured in your rclone configuration.',
        )


def _prompt_disconnect(app, provider_info):
    """Disconnect cloud storage confirmation."""
    def save(dialog):
        dialog.destroy()
        app.change(app.backend.backup_disconnect)

    rev_url = provider_info.get('revoke_url', '')
    desc = 'Disconnecting removes the local connection token and remote settings. Backed up cloud files remain safe in your cloud storage.'
    if rev_url:
        desc += f"\n\nTo fully revoke application access from your account, visit:\n{rev_url}"
    app.dialog('Disconnect cloud storage', 'Disconnect', [], save, desc)


def _prompt_toggle_encryption(app, data, folder_id, folder_name, currently_encrypted):
    """Confirm switching between encrypted and unencrypted."""
    action_text = 'Turn off encryption' if currently_encrypted else 'Enable end-to-end encryption'
    desc = (
        f"Do you want to enable end-to-end encryption for {folder_name}? Files will be scrambled with AES-256 before upload. "
        "They will not be browsable on the cloud provider's web interface."
        if not currently_encrypted
        else f"Do you want to turn off encryption for {folder_name}? Future backups will be stored unencrypted and browsable on the web."
    )

    def save(dialog):
        dialog.destroy()
        folders = [dict(x) for x in data['folders']]
        for item in folders:
            if item['id'] == folder_id:
                item['encrypt'] = not currently_encrypted
        app.change(lambda: app.backend.backup_change(folders=folders))

    app.dialog(action_text, 'Confirm', [], save, desc)


def _prompt_add_folder(app, data):
    """Add a custom directory via Gtk.FileChooserDialog."""
    chooser = Gtk.FileChooserDialog(
        title='Choose Folder to Back Up',
        transient_for=app.window,
        action=Gtk.FileChooserAction.SELECT_FOLDER,
    )
    chooser.add_button('Cancel', Gtk.ResponseType.CANCEL)
    btn_select = chooser.add_button('Select Folder', Gtk.ResponseType.ACCEPT)
    btn_select.add_css_class('suggested-action')

    def on_response(dialog, response):
        if response == Gtk.ResponseType.ACCEPT:
            gfile = chooser.get_file()
            if gfile:
                path = gfile.get_path()
                dialog.destroy()
                if path:
                    p_obj = Path(path).resolve()
                    from backup_service import resolve_folder_path
                    folders = [dict(x) for x in data['folders']]
                    # Prevent duplicate folders
                    if any(resolve_folder_path(x) == p_obj for x in folders):
                        app.notice(f"Folder '{p_obj.name}' is already in your backup list.", error=True)
                        return
                    if str(p_obj) == '/' or str(p_obj) == str(Path.home()):
                        app.notice('Backing up the entire root or home folder is not recommended. Please select specific subfolders.', error=True)
                        return
                    f_id = f"custom_{p_obj.name.lower()}_{len(folders)}"
                    encrypt_def = data['preferences'].get('encrypt_new_folders', False)
                    folders.append({
                        "id": f_id,
                        "name": p_obj.name,
                        "path": path,
                        "cloud_name": p_obj.name,
                        "enabled": True,
                        "encrypt": encrypt_def,
                    })
                    app.change(lambda: app.backend.backup_change(folders=folders))
        else:
            dialog.destroy()

    chooser.connect('response', on_response)
    chooser.present()


def _prompt_show_rules(app, data):
    """Dialog showing built-in exclusions and custom exclusion rules."""
    custom_rules = data['preferences'].get('custom_exclusions', [])
    entry = Gtk.Entry(placeholder_text='Add custom glob pattern (e.g. *.iso or logs/**)')

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    info = Gtk.Label(
        label='Built-in smart rules automatically exclude temporary files, development dependencies, and system caches.\nHard security rules always exclude sensitive keyrings and browser credentials.',
        wrap=True,
        xalign=0,
    )
    info.add_css_class('detail')
    box.append(info)

    scroller = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
    scroller.set_min_content_height(160)
    list_box = Gtk.ListBox()
    list_box.set_selection_mode(Gtk.SelectionMode.NONE)

    # Show sample smart rules
    for r in SMART_EXCLUSIONS[:10]:
        row = Gtk.ListBoxRow()
        row.set_child(Gtk.Label(label=f"Smart: {r}", xalign=0))
        list_box.append(row)

    for r in custom_rules:
        row = Gtk.ListBoxRow()
        row.set_child(Gtk.Label(label=f"Custom: {r}", xalign=0))
        list_box.append(row)

    scroller.set_child(list_box)
    box.append(scroller)
    box.append(Gtk.Label(label='Add custom pattern:', xalign=0))
    box.append(entry)

    def save(dialog):
        new_pattern = entry.get_text().strip()
        dialog.destroy()
        if new_pattern and new_pattern not in custom_rules:
            updated = list(custom_rules) + [new_pattern]
            app.change(lambda: app.backend.backup_change(custom_exclusions=updated))

    app.dialog('Exclusion Rules', 'Save Pattern', [box], save)


def _show_security_dialog(app):
    """Display comprehensive security explanation."""
    dialog = Gtk.Dialog(title='How Backup Protects Your Privacy', transient_for=app.window, modal=True)
    dialog.set_default_size(540, 480)
    dialog.add_button('Close', Gtk.ResponseType.CLOSE)

    content = dialog.get_content_area()
    content.set_spacing(12)
    content.set_margin_start(24)
    content.set_margin_end(24)
    content.set_margin_top(18)
    content.set_margin_bottom(24)

    header = Gtk.Label(label='Security & Privacy Architecture', xalign=0)
    header.add_css_class('page-title')
    content.append(header)

    scroller = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)

    # Keyring warning banner if Secret Service is inactive
    fresh = app.backend.backup()
    if not fresh.get('keyring_active', True):
        warn_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        warn_card.add_css_class('card')
        w_title = Gtk.Label(label='⚠️ Keyring Notice', xalign=0)
        w_title.add_css_class('row-name')
        w_desc = Gtk.Label(
            label='The Secret Service keyring daemon is currently not running. Your backup configuration key is protected by restricted file permissions (0600) in a private file in your home folder.',
            wrap=True,
            xalign=0,
        )
        w_desc.add_css_class('detail')
        warn_card.append(w_title)
        warn_card.append(w_desc)
        box.append(warn_card)

    items = [
        ("End-to-End Encryption", "When encryption is enabled, file contents and file names are scrambled with authenticated AES-256 (NaCl SecretBox) before leaving your computer. Cloud providers cannot inspect or index encrypted data."),
        ("Credentials at Rest", "All cloud tokens and encryption keys are stored in a dedicated configuration file protected by 0600 file permissions and encrypted with a secret key kept in your desktop system keyring (Secret Service)."),
        ("Least Privilege Scopes", "Backup requests restricted access scopes (such as Google Drive's drive.file scope), ensuring permission only to files and directories created by Backup itself, never existing cloud documents."),
        ("Localhost Callback Only", "During OAuth authorization, the temporary sign-in callback server listens strictly on this local device (127.0.0.1) on an ephemeral port and closes down immediately once sign-in completes."),
        ("Automatic Secret Filtering", "Built-in security rules always exclude sensitive system files, including GPG private keys, Secret Service keyrings, browser session cookies, and .env files, even if you back up your entire configuration."),
        ("No Telemetry & Clean Logs", "All sync logs are stored locally on your machine with access tokens, passwords and credentials automatically redacted. No usage data or analytics are collected."),
    ]

    for title, desc in items:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.add_css_class('card')
        lbl_t = Gtk.Label(label=title, xalign=0)
        lbl_t.add_css_class('row-name')
        lbl_d = Gtk.Label(label=desc, wrap=True, xalign=0)
        lbl_d.add_css_class('detail')
        card.append(lbl_t)
        card.append(lbl_d)
        box.append(card)

    scroller.set_child(box)
    content.append(scroller)
    dialog.connect('response', lambda *_: dialog.destroy())
    dialog.present()


def _prompt_recovery_kit(app, data):
    """View and export encryption recovery kit with explicit confirmation."""
    folder_name = data.get('folder_name', 'My Computer')
    prov_name = PROVIDERS.get(data.get('provider', ''), {}).get('name', 'Cloud storage')

    try:
        recovery_key = app.backend.backup_setup_encryption()
    except Exception as e:
        app.notice(f"Could not retrieve recovery key: {e}", error=True)
        return

    dialog = Gtk.Dialog(title='End-to-End Encryption Recovery Kit', transient_for=app.window, modal=True)
    dialog.set_default_size(520, -1)
    dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
    btn_confirm = dialog.add_button('Done', Gtk.ResponseType.ACCEPT)
    btn_confirm.set_sensitive(False)

    content = dialog.get_content_area()
    content.set_spacing(14)
    content.set_margin_start(24)
    content.set_margin_end(24)
    content.set_margin_top(18)
    content.set_margin_bottom(24)

    header = Gtk.Label(label='Encryption Recovery Key', xalign=0)
    header.add_css_class('page-title')
    content.append(header)

    warn_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    warn_card.add_css_class('card')
    warn_title = Gtk.Label(label='⚠️ Important: Keep this key safe', xalign=0)
    warn_title.add_css_class('row-name')
    warn_desc = Gtk.Label(
        label='If you lose access to this computer, you will need this key to decrypt and restore your encrypted files. '
              'Losing this key makes encrypted files permanently unrecoverable. No one can recover them without it.',
        wrap=True,
        xalign=0,
    )
    warn_desc.add_css_class('detail')
    warn_card.append(warn_title)
    warn_card.append(warn_desc)
    content.append(warn_card)

    key_entry = Gtk.Entry(text=recovery_key, editable=False)
    content.append(Gtk.Label(label='Your Recovery Key:', xalign=0))
    content.append(key_entry)

    btn_box = Gtk.Box(spacing=10)
    btn_export = Gtk.Button(label='Save Recovery Kit file…')
    export_status = Gtk.Label(label='', xalign=0)
    export_status.add_css_class('detail')

    check_saved = Gtk.CheckButton(label='I have saved my recovery key in a secure location')
    check_saved.connect('toggled', lambda w: btn_confirm.set_sensitive(w.get_active()))

    def on_export(*_):
        kit_text = generate_recovery_kit_text(folder_name, recovery_key, prov_name)
        out_path = Path.home() / f"Backup-Recovery-Kit-{folder_name.replace(' ', '_')}.txt"
        try:
            out_path.write_text(kit_text, encoding='utf-8')
            export_status.set_text(f"Saved to {out_path.name}")
            check_saved.set_active(True)
            app.notice(f"Recovery kit saved to {out_path}")
        except Exception as err:
            export_status.set_text(f"Error: {err}")

    btn_export.connect('clicked', on_export)
    btn_box.append(btn_export)
    btn_box.append(export_status)
    content.append(btn_box)
    content.append(check_saved)

    def on_response(_, response):
        dialog.destroy()
        if response == Gtk.ResponseType.ACCEPT:
            app.notice('Recovery key confirmed.')

    dialog.connect('response', on_response)
    dialog.present()


def _prompt_restore(app, data):
    """Restore files dialog supporting individual folders, previous versions, and complete restore."""
    remote_name = data.get('remote_name', '')
    folder_name = data.get('folder_name', '') or default_folder_name()
    enc_enabled = data.get('encryption_enabled', False)

    sources = [f"{remote_name}:{folder_name}"]
    source_labels = [f"Entire backup ({folder_name})"]

    for f in data.get('folders', []):
        sub_name = f.get('cloud_name') or f['name']
        if f.get('encrypt', False):
            sources.append(f"{remote_name}-crypt:{sub_name}")
            source_labels.append(f"{f['name']} (Encrypted)")
        else:
            sources.append(f"{remote_name}:{folder_name}/{sub_name}")
            source_labels.append(f"{f['name']}")

    # Discover available previous versions
    from backup_service import run_rclone
    unenc_prev = f"{remote_name}:{folder_name} (previous versions)"
    try:
        pv_res = run_rclone(["lsf", unenc_prev, "--dirs-only"], timeout=5)
        if pv_res.returncode == 0:
            for d in pv_res.stdout.splitlines():
                d_str = d.strip().rstrip('/')
                if d_str:
                    sources.append(f"{unenc_prev}/{d_str}")
                    source_labels.append(f"Previous version ({d_str})")
    except Exception:
        pass

    if enc_enabled:
        enc_prev = f"{remote_name}-crypt:(previous versions)"
        try:
            pv_enc = run_rclone(["lsf", enc_prev, "--dirs-only"], timeout=5)
            if pv_enc.returncode == 0:
                for d in pv_enc.stdout.splitlines():
                    d_str = d.strip().rstrip('/')
                    if d_str and f"Previous version ({d_str})" not in source_labels:
                        sources.append(f"{enc_prev}/{d_str}")
                        source_labels.append(f"Previous version ({d_str}) [Encrypted]")
        except Exception:
            pass

    drop = Gtk.DropDown.new_from_strings(source_labels)
    dest_entry = Gtk.Entry(placeholder_text='~/Restored files/<timestamp>')

    def on_restore(dialog):
        idx = drop.get_selected()
        dest_val = dest_entry.get_text().strip() or None
        dialog.destroy()
        if 0 <= idx < len(sources):
            sel_src = sources[idx]
            app.notice(f"Starting restore of {source_labels[idx]}…")
            app.change(lambda: app.backend.backup_restore(sel_src, dest_val))

    app.dialog(
        'Restore files from backup',
        'Restore now',
        [
            Gtk.Label(label='Choose folder or version to restore:', xalign=0),
            drop,
            Gtk.Label(label='Destination path (optional):', xalign=0),
            dest_entry,
        ],
        on_restore,
        'Files are copied safely without overwriting existing local files.',
    )


def _prompt_restore_existing_flow(app, data):
    """Restore from cloud on a new or unconfigured computer."""
    prov_options = ['drive', 'onedrive', 'dropbox', 'box', 'pcloud', 'webdav', 'sftp', 's3', 'alias']
    prov_labels = [PROVIDERS[p]['name'] for p in prov_options]
    drop = Gtk.DropDown.new_from_strings(prov_labels)
    key_entry = Gtk.PasswordEntry(placeholder_text='Recovery key (if encryption was enabled)')
    key_entry.set_show_peek_icon(True)

    def on_connect(dialog):
        idx = drop.get_selected()
        rec_key = key_entry.get_text().strip()
        dialog.destroy()
        if 0 <= idx < len(prov_options):
            sel_pid = prov_options[idx]
            if rec_key:
                app.backend.preferences.save({
                    **app.backend.preferences.read(),
                    "backup": {**app.backend.preferences.read().get("backup", {}), "encryption_enabled": True}
                })
            _prompt_provider_connect(app, data, sel_pid)

    app.dialog(
        'Restore from existing cloud backup',
        'Continue…',
        [
            Gtk.Label(label='1. Select the cloud provider containing your backup:', xalign=0),
            drop,
            Gtk.Label(label='2. Enter your Recovery Key (if you used end-to-end encryption):', xalign=0),
            key_entry,
        ],
        on_connect,
        'Sign in to your cloud storage account. You will then be able to choose which backed-up folders to download.',
    )


def _open_url(url: str):
    """Open URL in default web browser."""
    if url:
        try:
            subprocess.Popen(['xdg-open', url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
