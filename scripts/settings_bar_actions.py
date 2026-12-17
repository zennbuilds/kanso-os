"""Modal editor for the three positions on the bar."""
from copy import deepcopy
import shlex

from gi.repository import Gdk, GObject, Gtk

from shell_icons import gicon
from shell_preferences import BAR_ACTIONS, bar_actions, launcher_gicon, validate


def open_editor(app, data):
    modules = deepcopy(data['modules'])
    regions = bar_actions(data)
    use_defaults = data['action_layout'] is None
    current = 0
    saving = False
    area_names = ('Top', 'Middle', 'Bottom') if data['position'] in {'left', 'right'} else ('Left', 'Middle', 'Right')

    editor = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    tabs = Gtk.Box(homogeneous=True)
    tabs.add_css_class('linked')
    editor.append(tabs)
    rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
    rows.add_css_class('bar-action-list')
    scroll = Gtk.ScrolledWindow(vexpand=True, min_content_height=285, child=rows)
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    editor.append(scroll)
    detail = Gtk.Label(xalign=0, wrap=True, visible=False)
    detail.add_css_class('error')
    editor.append(detail)
    toolbar = Gtk.Box(spacing=8)
    editor.append(toolbar)

    def action_details(action):
        if action.startswith('custom:'):
            return modules[int(action.split(':')[1])]['label'], 'application-x-executable-symbolic'
        return BAR_ACTIONS[action]

    def show_error(message):
        detail.set_label(str(message))
        detail.set_visible(bool(message))

    def icon_button(icon, label, callback):
        button = Gtk.Button(icon_name=icon, tooltip_text=label)
        button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        button.add_css_class('flat')
        button.connect('clicked', lambda *_: callback())
        return button

    def locate(action):
        return next((index for index, region in enumerate(regions) if action in region), None)

    def move(action, destination, before=None, focus_control='position'):
        nonlocal use_defaults, current
        origin = locate(action)
        if origin is None or before == action:
            return False
        regions[origin].remove(action)
        target = regions[destination]
        target.insert(target.index(before) if before in target else len(target), action)
        use_defaults = False
        current = destination
        redraw(action, focus_control)
        return True

    def enable_drop(widget, index, row_action=None):
        def dropped(_target, action, _x, y):
            if action == row_action:
                return False
            before = row_action
            if row_action and y >= widget.get_height() / 2:
                next_index = regions[index].index(row_action) + 1
                before = next(iter(regions[index][next_index:next_index + 1]), None)
            return move(action, index, before)

        drop = Gtk.DropTarget.new(str, Gdk.DragAction.MOVE)
        drop.connect('drop', dropped)
        widget.add_controller(drop)

    def select_area(index):
        nonlocal current
        if current != index:
            current = index
            redraw()
            scroll.get_vadjustment().set_value(0)

    area_buttons = []
    for index, name in enumerate(area_names):
        tab = Gtk.ToggleButton(label=name, hexpand=True)
        if area_buttons:
            tab.set_group(area_buttons[0])
        tab.add_css_class('bar-action-area')
        tab.connect('toggled', lambda button, i=index: button.get_active() and select_area(i))
        area_buttons.append(tab)
        tabs.append(tab)
        enable_drop(tab, index)

    add = Gtk.MenuButton(label='Add action', always_show_arrow=True)
    toolbar.append(add)

    def delete_command(action):
        nonlocal use_defaults
        removed = int(action.split(':')[1])
        modules.pop(removed)
        for region in regions:
            for i, item in enumerate(region):
                if item.startswith('custom:') and int(item.split(':')[1]) > removed:
                    region[i] = f'custom:{int(item.split(":")[1]) - 1}'
        use_defaults = False
        redraw()

    def open_command():
        form = Gtk.Dialog(title='New bar command', modal=True, transient_for=dialog)
        form.add_css_class('bar-action-editor')
        form.add_button('Cancel', Gtk.ResponseType.CANCEL)
        submit = form.add_button('Add command', Gtk.ResponseType.ACCEPT)
        submit.add_css_class('suggested-action')
        form.set_default_response(Gtk.ResponseType.ACCEPT)
        body = form.get_content_area()
        body.set_spacing(8)
        body.set_margin_start(20)
        body.set_margin_end(20)
        body.set_margin_top(12)
        body.set_margin_bottom(12)
        name = Gtk.Entry(placeholder_text='Name', max_length=24, activates_default=True)
        command = Gtk.Entry(placeholder_text='Command (e.g. kitty nvim)', activates_default=True)
        error = Gtk.Label(wrap=True, xalign=0, visible=False)
        error.add_css_class('error')
        for title, field in (('Name', name), ('Command', command)):
            field.update_property([Gtk.AccessibleProperty.LABEL], [title])
            body.append(field)
        body.append(error)

        def response(_window, result):
            if result == Gtk.ResponseType.ACCEPT:
                try:
                    item = {'label': name.get_text().strip(), 'command': shlex.split(command.get_text())}
                    validate({**data, 'modules': modules + [item], 'action_layout': regions})
                except ValueError as problem:
                    error.set_label(str(problem))
                    error.set_visible(True)
                    return
                modules.append(item)
                add_action(f'custom:{len(modules) - 1}')
            form.destroy()

        form.connect('response', response)
        form.present()
        name.grab_focus()

    def add_action(action):
        nonlocal use_defaults
        use_defaults = False
        regions[current].append(action)
        redraw(action)

    def populate_library():
        library = Gtk.Popover()
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        list_scroll = Gtk.ScrolledWindow(propagate_natural_height=True,
                                         max_content_height=260, child=content)
        list_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        library.set_child(list_scroll)
        add.set_popover(library)
        for action in (*BAR_ACTIONS, *(f'custom:{i}' for i in range(len(modules)))):
            if locate(action) is not None:
                continue
            label, _ = action_details(action)
            line = Gtk.Box(spacing=4)
            item = Gtk.Button(label=label, hexpand=True)
            item.add_css_class('flat')
            item.connect('clicked', lambda _button, a=action: (library.popdown(), add_action(a)))
            line.append(item)
            if action.startswith('custom:'):
                line.append(icon_button('user-trash-symbolic', f'Delete saved command {label}',
                                       lambda a=action: (library.popdown(), delete_command(a))))
            content.append(line)
        if len(modules) < 8:
            create = Gtk.Button(label='New command…')
            create.connect('clicked', lambda *_: (library.popdown(), open_command()))
            content.append(create)
        if content.get_first_child() is None:
            content.append(Gtk.Label(label='All actions are on the bar.'))

    def remove(action):
        nonlocal use_defaults
        use_defaults = False
        regions[current].remove(action)
        redraw()
        add.grab_focus()

    def redraw(focus=None, focus_control='position'):
        area_buttons[current].set_active(True)
        while child := rows.get_first_child():
            rows.remove(child)
        region = regions[current]
        if not region:
            empty = Gtk.Label(label='No actions here', xalign=0)
            empty.set_margin_top(10)
            empty.set_margin_bottom(10)
            empty.add_css_class('dim-label')
            rows.append(empty)
        for index, action in enumerate(region):
            label, icon = action_details(action)
            row = Gtk.ListBoxRow(activatable=False, selectable=False)
            content = Gtk.Box(spacing=8)
            row.set_child(content)
            rows.append(row)
            enable_drop(row, current, action)

            grip = Gtk.Image.new_from_icon_name('list-drag-handle-symbolic')
            grip.add_css_class('bar-action-grip')
            grip.set_cursor_from_name('grab')
            grip.set_tooltip_text('Drag to reorder or move to another position')
            drag = Gtk.DragSource(actions=Gdk.DragAction.MOVE,
                                  content=Gdk.ContentProvider.new_for_value(GObject.Value(str, action)))
            grip.add_controller(drag)
            content.append(grip)

            image = Gtk.Image.new_from_gicon(launcher_gicon(data, app.palette) if action == 'launcher'
                                             else gicon(icon, app.palette))
            image.set_pixel_size(18)
            content.append(image)
            content.append(Gtk.Label(label=label, xalign=0, hexpand=True))

            up = icon_button('go-up-symbolic', f'Move {label} up',
                             lambda a=action, i=index: move(a, current, regions[current][i - 1], 'up'))
            up.set_sensitive(index > 0)
            content.append(up)
            down = icon_button('go-down-symbolic', f'Move {label} down',
                               lambda a=action, i=index: move(a, current,
                                   next(iter(regions[current][i + 2:i + 3]), None), 'down'))
            down.set_sensitive(index + 1 < len(region))
            content.append(down)
            destinations = Gtk.Popover()
            choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            destinations.set_child(choices)
            move_menu = Gtk.MenuButton(icon_name='go-jump-symbolic', popover=destinations,
                                       tooltip_text=f'Move {label} to another position')
            move_menu.update_property([Gtk.AccessibleProperty.LABEL], [f'Move {label} to another position'])
            move_menu.add_css_class('flat')
            for destination, name in enumerate(area_names):
                if destination != current:
                    target = Gtk.Button(label=f'Move to {name.lower()}')
                    target.connect('clicked', lambda _button, a=action, d=destination, p=destinations:
                                   (p.popdown(), move(a, d)))
                    choices.append(target)
            content.append(move_menu)
            content.append(icon_button('edit-delete-symbolic', f'Remove {label} from bar',
                                       lambda a=action: remove(a)))
            if action == focus:
                preferred = {'up': up, 'down': down}.get(focus_control, move_menu)
                (preferred if preferred.get_sensitive() else move_menu).grab_focus()
        populate_library()

    def restore():
        nonlocal regions, use_defaults
        use_defaults = True
        regions = bar_actions({**data, 'modules': modules, 'action_layout': None})
        redraw()

    toolbar.append(app.button('Restore default order', restore))

    def save(window):
        nonlocal saving
        if saving:
            return
        saving = True
        show_error('')
        window.set_response_sensitive(Gtk.ResponseType.CANCEL, False)
        accept = window.get_widget_for_response(Gtk.ResponseType.ACCEPT)
        accept.set_sensitive(False)
        editor.set_sensitive(False)
        changes = {'modules': deepcopy(modules), 'action_layout': None if use_defaults else deepcopy(regions)}

        def failed(error):
            nonlocal saving
            saving = False
            window.set_response_sensitive(Gtk.ResponseType.CANCEL, True)
            editor.set_sensitive(True)
            accept.set_sensitive(True)
            show_error(error)

        app.change(lambda: app.backend.shell_change(**changes), refresh=False,
                   callback=lambda _: window.destroy(), on_error=failed, source=accept)

    title = 'Customize bar actions'
    header = Gtk.HeaderBar(show_title_buttons=False, title_widget=Gtk.Label(label=title))
    dialog = app.dialog(title, 'Save changes', [editor], save, titlebar=header)
    dialog.connect('close-request', lambda *_: saving)
    dialog.add_css_class('bar-action-editor')
    dialog.set_default_size(580, 560)
    redraw()
