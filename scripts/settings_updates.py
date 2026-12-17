"""Explicit package checks and a reviewable terminal update flow."""
from datetime import datetime
from gi.repository import Gtk


def build(app, box, data):
    card = app.section(box, 'System updates')
    count = len(data['repository']) + len(data['aur'])
    title = f'{count} update' + ('' if count == 1 else 's') + ' available' if count else ('Up to date at last check' if data['checked'] and not data['error'] else 'Check for updates')
    detail = 'Repository packages through pacman · community packages through yay.'
    if data['checked']:
        detail += '\nLast checked ' + datetime.fromisoformat(data['checked']).astimezone().strftime('%d %B, %H:%M')
    def checked(result):
        app.show_page('updates')
    app.row(card, title, detail, app.button('Check now', lambda: app.submit(app.backend.updates_check, checked)))
    if not data['available']:
        app.row(card, 'Update checker unavailable', 'Install pacman-contrib to check repository packages without altering the system package database.')
    app.row(card, 'Review and update', 'Open the package manager in a terminal to review changes, authenticate and follow installation progress.', app.button('Review updates…', lambda: app.submit(app.backend.updates_launch), suggested=bool(count)))
    if data['error']:
        label = Gtk.Label(label=data['error'], wrap=True, xalign=0, css_classes=['message'])
        box.append(label)
    overview = app.section(box, 'Installed packages')
    installed = f"{data['installed']} packages" if data['installed'] is not None else 'Package count unavailable'
    foreign = f"{data['foreign']} outside the official repositories. " if data['foreign'] is not None else 'Community package count unavailable. '
    app.row(overview, installed, foreign + ('yay is available for AUR updates.' if data['yay'] else 'yay is unavailable; the update action uses pacman.'))
    for key, title in [('repository', 'Repository updates'), ('aur', 'AUR updates')]:
        if data[key]:
            group = app.section(box, title)
            for line in data[key][:100]:
                app.row(group, line)
            if len(data[key]) > 100:
                app.row(group, 'More packages', 'Review the complete list in the update terminal.')
