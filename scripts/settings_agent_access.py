"""Small native page for the local computer-use permission and its real service."""
import json
import shlex

from gi.repository import Gdk, GLib, Gtk


def summary(data):
    if not data['setup_ready']:
        return 'Desktop setup needed', data['error']
    if not data['installed']:
        return 'Driver needs installation', data['error']
    if not data['enabled']:
        return 'Access is off', 'Agents using this desktop connection cannot inspect or control apps.'
    if not data['running']:
        return 'Access needs attention', data['error'] or 'The session service is unavailable. Restart access or view its log.'
    if not data['native_wayland'] or not data['atspi']:
        return 'Access is limited', 'App accessibility is unavailable.' if not data['atspi'] else 'Native Wayland is unavailable.'
    return 'Access is running', f"Native Wayland · accessibility connected · {data['window_count']} open windows discovered"


def build(app, box, data):
    box.add_css_class('agent-page')
    card = app.section(box, 'Desktop connection')
    status_title, status_detail = summary(data)
    status_row = app.row(card, status_title, status_detail)
    status_row.add_css_class('agent-status')
    labels = status_row.get_first_child()
    title_label = labels.get_first_child()
    detail_label = title_label.get_next_sibling()
    switch = Gtk.Switch(active=data['enabled'], valign=Gtk.Align.CENTER, vexpand=False, hexpand=False)
    switch_handler = switch.connect('state-set', lambda widget, active: (app.change(lambda: app.backend.agent_access_change(active), source=widget), False)[1])
    switch.set_sensitive(data['setup_ready'] and data['installed'] and data['session'])
    app.row(card, 'Allow agent access',
            'Allow connected agents to see app content, capture windows and operate accessible controls. Turning this off disconnects all managed clients.', switch)
    install_button = app.button('Install Driver' if not data['installed'] else 'Check installation', lambda: app.change(app.backend.agent_access_install))
    install_button.set_sensitive(data['setup_ready'])
    app.row(card, 'Cua Driver', f"Version {data['version']} · local CLI and MCP · no model subscription or cloud account required", install_button)
    if data['enabled'] or data['error'] and data['installed']:
        app.row(card, 'Restart access', 'Reconnect your agent after a service restart.',
                app.button('Restart', lambda: app.change(lambda: app.backend.agent_access_change(True))))
    # Also available for malformed private state, when the switch cannot report
    # enablement. Revocation never depends on a successful read of that state.
    app.row(card, 'Stop and revoke', 'Stop this desktop connection for every agent.',
            app.button('Stop access', lambda: app.change(lambda: app.backend.agent_access_change(False))))

    capabilities = app.section(box, 'What agents can do')
    app.row(capabilities, 'App controls and window captures', 'Read app content, activate accessible buttons and edit supported fields. App support varies.')
    limitation = app.row(capabilities, 'Keyboard and pointer input unavailable', 'Raw typing, hotkeys and pointer movement need a compatible Hyprland plugin. This installation supports accessibility controls instead.')
    limitation.add_css_class('agent-status')
    app.row(capabilities, 'Permission stays on this computer', 'Access resumes at your next Hyprland login. Copying your preferences never grants access on another computer.')

    from agent_harnesses import available, launch
    agents = app.section(box, 'Launch an agent')
    installed = available()
    for command, name in installed:
        app.row(agents, name, 'Open a terminal agent in your home folder.', app.button('Launch', lambda c=command: app.submit(lambda: launch(c))))
    if not installed:
        app.row(agents, 'No local harness detected', 'Install your preferred Codex, Claude Code, OpenCode or Gemini CLI. They will appear here automatically.')

    connection = app.section(box, 'Connect an agent')
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    content.append(Gtk.Label(label='Use this managed command for the CLI or a standard stdio MCP connection. Add this server alongside your existing servers. Restart the agent session if new tools are not discovered.', xalign=0, wrap=True))
    config = json.dumps({'mcpServers': {'desktop-cua': {'command': data['cli'], 'args': ['mcp']}}}, indent=2)
    setup = 'codex mcp add desktop-cua -- ' + shlex.quote(data['cli']) + ' mcp'
    text = setup + '\n\n' + config + '\n\nCLI: ' + shlex.quote(data['cli']) + ' call list_windows \'{}\''
    connection_label = Gtk.Label(label=text, xalign=0, wrap=True, selectable=True)
    connection_label.add_css_class('connection-code')
    content.append(connection_label)
    content.append(app.button('Copy MCP configuration', lambda: Gdk.Display.get_default().get_clipboard().set(config)))
    content.append(Gtk.LinkButton(uri='https://cua.ai/docs/cua-driver/guides/connect-your-agent', label='Cua connection guide', halign=Gtk.Align.START))
    content.set_margin_start(18)
    content.set_margin_end(18)
    content.set_margin_top(16)
    content.set_margin_bottom(16)
    connection.append(content)

    troubleshooting = Gtk.Expander(label='Troubleshooting and removal')
    details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    details.append(Gtk.Label(label='Live service status updates automatically. If access is limited, reopen the affected app so it can publish its accessibility controls. A background-unavailable refusal does not mean foreground input will work: raw Hyprland input needs a compatible plugin. The experimental release recipe requires a different, exact compositor and compiler build. View the service log for startup and session errors.', xalign=0, wrap=True))
    error_label = Gtk.Label(label=data['error'], xalign=0, wrap=True, selectable=True)
    error_label.add_css_class('message')
    error_label.add_css_class('error')
    error_label.set_visible(bool(data['error']))
    box.append(error_label)
    log_label = Gtk.Label(xalign=0, wrap=True, selectable=True)
    log_label.add_css_class('detail')
    details.append(app.button('View service log', lambda: app.submit(app.backend.agent_access_log, lambda log: log_label.set_text(log[-6000:]))))
    details.append(log_label)
    details.append(app.button('Remove Driver', lambda: app.change(app.backend.agent_access_remove)))
    details.append(Gtk.Label(label='Removal stops access and removes verified Driver files owned by this integration. Your agent configuration and unrelated Cua installations are preserved. This page remains available for reinstallation.', xalign=0, wrap=True))
    troubleshooting.set_child(details)
    box.append(troubleshooting)

    generation = app.generation
    refreshing = [False]
    def update(current):
        refreshing[0] = False
        if app.generation != generation:
            return
        title, detail = summary(current)
        title_label.set_text(title)
        detail_label.set_text(detail)
        error_label.set_text(current['error'])
        error_label.set_visible(bool(current['error']))
        switch.handler_block(switch_handler)
        switch.set_active(current['enabled'])
        switch.set_state(current['enabled'])
        switch.handler_unblock(switch_handler)
        switch.set_sensitive(current['setup_ready'] and current['installed'] and current['session'])
        install_button.set_sensitive(current['setup_ready'])
    def failed(error):
        refreshing[0] = False
        if app.generation == generation:
            title_label.set_text('Access needs attention')
            detail_label.set_text(str(error))
    def refresh():
        if app.generation != generation or not app.window:
            return GLib.SOURCE_REMOVE
        if not app.busy and not refreshing[0]:
            refreshing[0] = True
            app.submit(app.backend.agent_access, update, failed, busy=False)
        return GLib.SOURCE_CONTINUE
    GLib.timeout_add_seconds(3, refresh)
