"""Bar preferences and personal actions, using the native Settings controls."""
from copy import deepcopy
from gi.repository import Gdk, Gtk
from shell_preferences import (
    LAUNCHER_ICONS, BATTERY_LAYOUTS, LAYOUTS, POSITIONS,
    DEFAULTS, FINE_TUNE_KEYS, has_custom_tuning, valid_connector,
)


def _labeled_field(title, widget):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    label = Gtk.Label(label=title, xalign=0)
    label.add_css_class('row-name')
    widget.update_property([Gtk.AccessibleProperty.LABEL], [title])
    box.append(label)
    box.append(widget)
    return box


def _display_controls(app, card, data):
    from settings_power import _profile_check, _register_popover

    display = Gdk.Display.get_default()
    model = display.get_monitors() if display else None
    positions = list(POSITIONS)
    custom = data['provider'] == 'custom'
    outputs = {}
    checks = {}
    dropdowns = {}
    syncing = False

    def change_mode(active):
        if not syncing:
            connected = tuple(outputs)
            app.change(lambda: app.backend.shell_change(
                show_on_all_displays=active, connected_displays=connected), refresh=False)
            selection_row.set_visible(not active)
            selection_separator.set_visible(not active)

    all_displays = app.toggle(data['show_on_all_displays'], change_mode)
    all_displays.set_sensitive(custom)
    app.row(card, 'Show bar on all displays', '', all_displays,
            aliases='monitor visibility enable disable show hide')
    picker = Gtk.MenuButton(css_classes=['profile-picker'])
    picker.set_size_request(152, -1)
    menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2,
                   css_classes=['profile-picker-menu'])
    popover = Gtk.Popover(has_arrow=False, halign=Gtk.Align.END, child=menu)
    _register_popover(app, popover)
    picker.set_popover(popover)
    selection_row = app.row(card, 'Displays', '', picker, aliases='monitor bar visibility')
    selection_separator = selection_row.get_prev_sibling()

    positioning = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    card.append(Gtk.Separator())
    card.append(positioning)

    def update(new_data):
        nonlocal data, syncing
        data = new_data
        syncing = True
        try:
            all_displays.set_active(data['show_on_all_displays'])
            selective = not data['show_on_all_displays']
            selection_row.set_visible(selective)
            selection_separator.set_visible(selective)
            visible = data['visible_displays']
            for name, check in checks.items():
                check.set_active(visible is None or name in visible)
            count = sum(check.get_active() for check in checks.values())
            picker.set_label(f'{count} of {len(checks)} selected' if checks else 'No displays')
            picker.set_sensitive(custom and bool(checks))
            for name, dropdown in dropdowns.items():
                edge = data['display_positions'].get(name, data['position'])
                dropdown.handler_block(dropdown._selection_handler)
                try:
                    dropdown.set_selected(positions.index(edge))
                finally:
                    dropdown.handler_unblock(dropdown._selection_handler)
        finally:
            syncing = False

    def rebuild(*_):
        outputs.clear()
        if model is not None:
            for index in range(model.get_n_items()):
                monitor = model.get_item(index)
                name = monitor.get_connector()
                if not valid_connector(name):
                    continue
                label = monitor.get_model() or name
                if name.startswith(('eDP-', 'LVDS-', 'DSI-')):
                    label = 'Built-in display'
                outputs[name] = label

        popover.popdown()
        for parent in (menu, positioning):
            while (child := parent.get_first_child()) is not None:
                parent.remove(child)
        checks.clear()
        dropdowns.clear()
        for name, label in outputs.items():
            text = label if label == name else f'{label} · {name}'
            check = Gtk.CheckButton()
            tick = _profile_check(False)
            check_box = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER, hexpand=True)
            check_box.append(tick)
            check_box.append(Gtk.Label(label=text, xalign=0, hexpand=True))
            check.set_child(check_box)

            def toggled(widget, connector=name, tick=tick):
                tick.set_profile_active(widget.get_active())  # type: ignore[attr-defined]
                if not syncing:
                    visible = widget.get_active()
                    count = sum(item.get_active() for item in checks.values())
                    picker.set_label(f'{count} of {len(checks)} selected')
                    connected = tuple(outputs)
                    app.change(lambda: app.backend.shell_change(
                        display_visibility=(connector, visible), connected_displays=connected),
                        refresh=False, source=picker)

            check.connect('toggled', toggled)
            checks[name] = check
            menu.append(check)

        multiple = len(outputs) > 1
        detail = ('(…or right-click and drag the bar to move it!)'
                  if custom else 'Available with the custom shell.')
        if multiple or not outputs:
            app.row(positioning, 'Position', detail if outputs else 'No displays detected.',
                    aliases='bar position dock edge top left bottom right')
        for name, label in outputs.items():
            edge = data['display_positions'].get(name, data['position'])
            dropdown = app.dropdown(list(POSITIONS.values()), positions.index(edge),
                                    lambda index, connector=name: app.change(
                                        lambda: app.backend.shell_change(
                                            display_position=(connector, positions[index])), refresh=False))
            dropdown.set_sensitive(custom)
            dropdowns[name] = dropdown
            # Only show connector IDs where the monitor name is ambiguous.
            duplicate = list(outputs.values()).count(label) > 1
            title = (f'{label} · {name}' if duplicate else label) if multiple else 'Position'
            app.row(positioning, title, '' if multiple else detail, dropdown,
                    aliases='bar position dock edge top left bottom right', separator=False)
            if multiple:
                dropdown.update_property([Gtk.AccessibleProperty.LABEL], [f'Position on {title}'])
        update(data)

    rebuild()
    app.watch_bar_displays(model, rebuild, update)


def build(app, box, data):
    customized = has_custom_tuning(data)
    card = app.section(box, None)
    layouts = list(LAYOUTS)
    app.row(card, 'Layout', '', app.dropdown(list(LAYOUTS.values()), layouts.index(data['layout']), lambda index: app.change(lambda: app.backend.shell_change(layout=layouts[index]), refresh=False)))
    _display_controls(app, card, data)
    app.row(card, 'Corners', '', app.dropdown(['Rounded', 'Square'], int(data['corners'] == 'square'), lambda index: app.change(lambda: app.backend.shell_change(corners='square' if index else 'rounded'), refresh=False)))
    outline_width = app.slider(data['outline_width'], lambda value: app.change(lambda: app.backend.shell_change(outline_width=value, fine_tune=True), refresh=False), minimum=1, maximum=4, suffix=' px')
    outline_contrast = app.slider(data['outline_strength'], lambda value: app.change(lambda: app.backend.shell_change(outline_strength=value, fine_tune=True), refresh=False), minimum=10, maximum=100, suffix='%')
    outline_width.set_sensitive(data['contour'])
    outline_contrast.set_sensitive(data['contour'])
    app.row(card, 'Outlines', '',
            app.toggle(data['contour'], lambda value: (
                outline_width.set_sensitive(value),
                outline_contrast.set_sensitive(value),
                app.change(lambda: app.backend.shell_change(contour=value), refresh=False),
            )))
    app.row(card, 'Drop shadow', '', app.toggle(data['shadow'], lambda value: app.change(lambda: app.backend.shell_change(shadow=value), refresh=False)))

    style_more = app.advanced(card, 'Typography, transparency & spacing', standalone=False)
    from shell_typography import bar_font
    # Keep the control readable at UI scale even for display fonts with a pixel grid.
    font = Gtk.FontButton(font=bar_font(app.palette, data))
    font.set_sensitive(data['font'] != 'theme')
    font.connect('font-set', lambda widget: app.change(lambda: app.backend.shell_change(font=widget.get_font()), refresh=False))
    app.row(style_more, 'Use theme font', 'Follow this theme’s typography.',
            app.toggle(data['font'] == 'theme', lambda value: (font.set_sensitive(not value), app.change(lambda: app.backend.shell_change(font='theme' if value else 'Sans 11'), refresh=False))))
    app.row(style_more, 'Font', '', font)
    transparent = app.slider(data['bar_transparency'], lambda value: app.change(lambda: app.backend.shell_change(bar_transparency=value), refresh=False), minimum=0, maximum=70, suffix='%')
    transparent.set_sensitive(data['translucent'])
    transparency_detail = (
        'Other surfaces are adjusted in Appearance.'
        if data['translucent']
        else 'Turn on Translucent backgrounds in Appearance to adjust bar transparency.'
    )
    app.row(style_more, 'Bar transparency', transparency_detail, transparent, aliases='opacity blur translucent')
    for key, label, detail, low, high in [
        ('pill_padding', 'Pill padding across the bar', '', 2, 16),
        ('pill_padding_h', 'Pill padding along the bar', '', 4, 32),
        ('icon_size', 'Status icon size', '', 16, 32),
    ]:
        control = app.slider(data[key], lambda value, k=key: app.change(lambda: app.backend.shell_change(**{k: value, 'fine_tune': True}), refresh=False), minimum=low, maximum=high, suffix=' px')
        app.row(style_more, label, detail, control, aliases='icon scale size larger smaller pill padding vertical horizontal inward margin capsule')
    app.row(style_more, 'Outline thickness', '', outline_width)
    app.row(style_more, 'Outline contrast', '', outline_contrast)
    for edge, label in (('top', 'Screen edge margin'), ('right', 'End margin'), ('bottom', 'Window gap'), ('left', 'Start margin')):
        control = app.slider(data['margins'][edge], lambda value, e=edge: app.change(lambda: app.backend.shell_change(margins={**app.backend.shell()['margins'], e: value}, fine_tune=True), refresh=False), minimum=0, maximum=100, suffix=' px')
        app.row(style_more, label, '' if edge != 'bottom' else 'Space between the bar and application windows.', control)
    reset_btn = app.button('Reset sliders', lambda: app.change(lambda: app.backend.shell_change(**{k: deepcopy(DEFAULTS[k]) for k in FINE_TUNE_KEYS}, fine_tune=False)))
    reset_btn.set_sensitive(customized)
    app.row(style_more, 'Default proportions',
            'Restore stock icon sizes, pill padding, outlines, and margins.' if customized else 'All proportion sliders are at their stock defaults.',
            reset_btn, aliases='reset defaults restore curated proportions sliders')

    indicators = app.section(box, 'Indicators')
    batteries = list(BATTERY_LAYOUTS)
    app.row(indicators, 'Battery icon & percentage', '', app.segmented(['Beside', 'Icon only', 'Inside'], batteries.index(data['battery_layout']), lambda index: app.change(lambda: app.backend.shell_change(battery_layout=batteries[index]), refresh=False)), aliases='battery layout variants display')
    app.row(indicators, 'Laptop status icon', 'Shows external display and battery saver status.',
            app.toggle(data['status_led'], lambda value: app.change(lambda: app.backend.shell_change(status_led=value), refresh=False)),
            aliases='led status dot light battery mode indicator')
    import night_light
    if night_light.is_supported():
        strength = app.slider(data['night_strength'], lambda value: app.change(lambda: app.backend.shell_change(night_strength=value), refresh=False))
        app.row(indicators, 'Night light strength', '', strength)
    icons = list(LAUNCHER_ICONS)
    app.row(indicators, 'Launcher icon', '',
            app.dropdown(list(LAUNCHER_ICONS.values()), icons.index(data['launcher_icon']), lambda index: app.change(lambda: app.backend.shell_change(launcher_icon=icons[index]), refresh=False,
                            callback=lambda _: app.submit(app.backend.shell, app.update_navigation_icons, busy=False))))
    launcher_more = app.advanced(indicators, 'Custom launcher icon & size', standalone=False)
    launcher_size = app.slider(data['launcher_icon_size'], lambda value: app.change(lambda: app.backend.shell_change(launcher_icon_size=value, fine_tune=True), refresh=False), minimum=20, maximum=40, suffix=' px')
    app.row(launcher_more, 'Launcher icon size', '', launcher_size, aliases='icon scale size larger smaller launcher')
    def choose_icon():
        field = Gtk.Entry(text=data['launcher_custom_icon'], placeholder_text='Absolute path to an SVG or PNG')
        def saved(dialog):
            from pathlib import Path
            value = field.get_text().strip()
            if value and not Path(value).expanduser().is_file():
                app.notice('Choose an existing SVG or PNG file.', True)
                return
            dialog.destroy()
            app.change(lambda: app.backend.shell_change(launcher_custom_icon=value))
        app.dialog('Custom launcher icon', 'Save', [_labeled_field('Icon file path', field)], saved, 'Use your own SVG or PNG icon, or leave the path empty to use the selected built-in symbol.')
    icon_controls = Gtk.Box(spacing=8)
    if data['launcher_custom_icon']:
        icon_controls.append(app.button('Clear', lambda: app.change(lambda: app.backend.shell_change(launcher_custom_icon=''))))
    icon_controls.append(app.button('Choose…', choose_icon))
    app.row(launcher_more, 'Your own launcher icon', data['launcher_custom_icon'] or 'Optional SVG or PNG image.', icon_controls)

    from settings_bar_actions import open_editor
    customization = app.section(box, 'Customize actions')
    edit = app.button('Edit bar actions…', lambda: app.submit(
        app.backend.shell, lambda current: open_editor(app, current)))
    app.row(customization, 'Bar actions', 'Arrange built-in controls and your own app shortcuts.',
            edit, aliases='add remove reorder move groups pills modules custom commands')
