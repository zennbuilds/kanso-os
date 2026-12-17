#!/usr/bin/env python3
"""Expose an active Backup transfer in desktop StatusNotifier trays."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from gi.repository import Gio, GLib

ITEM = '''
<node>
  <interface name="org.kde.StatusNotifierItem">
    <method name="Activate"><arg type="i"/><arg type="i"/></method>
    <method name="SecondaryActivate"><arg type="i"/><arg type="i"/></method>
    <method name="ContextMenu"><arg type="i"/><arg type="i"/></method>
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
  </interface>
</node>
'''


def open_backup() -> None:
    subprocess.Popen([sys.executable, str(Path(__file__).with_name('settings_app.py')), '--page', 'backup'],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def notify_background(bus: Gio.DBusConnection) -> None:
    server = 'org.freedesktop.Notifications'
    path = '/org/freedesktop/Notifications'
    loop = GLib.MainLoop()
    notification = 0

    def signal_received(_bus, _sender, _path, _interface, name, parameters):
        identifier, argument = parameters.unpack()
        if identifier == notification:
            if name == 'ActionInvoked' and argument == 'open':
                open_backup()
            loop.quit()

    subscribed = bus.signal_subscribe(server, server, None, path, None, Gio.DBusSignalFlags.NONE, signal_received)
    try:
        reply = bus.call_sync(server, path, server, 'Notify',
                              GLib.Variant('(susssasa{sv}i)', ('Backup', 0, 'emblem-synchronizing-symbolic',
                                  'Backup continues in the background',
                                  'Open Backup to see progress or pause the upload.', ['open', 'Open Backup'], {}, 8000)),
                              GLib.VariantType.new('(u)'), Gio.DBusCallFlags.NONE, 5000, None)
        notification, = reply.unpack()
        GLib.timeout_add_seconds(60, lambda: (loop.quit(), GLib.SOURCE_REMOVE)[1])
        loop.run()
    except GLib.Error:
        pass
    finally:
        bus.signal_unsubscribe(subscribed)


def main() -> int:
    worker = os.getppid()
    try:
        connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except GLib.Error:
        return 0
    if '--notification' in sys.argv:
        notify_background(connection)
        return 0
    loop = GLib.MainLoop()
    node = Gio.DBusNodeInfo.new_for_xml(ITEM)
    properties = {
        'Category': GLib.Variant('s', 'ApplicationStatus'),
        'Id': GLib.Variant('s', 'org.kanso_os.Backup'),
        'Title': GLib.Variant('s', 'Backup in progress'),
        'Status': GLib.Variant('s', 'Active'),
        'IconName': GLib.Variant('s', 'emblem-synchronizing-symbolic'),
        'ItemIsMenu': GLib.Variant('b', False),
        'ToolTip': GLib.Variant('(sa(iiay)ss)', ('', [], 'Backup in progress', 'Open Backup to see progress or pause.')),
    }

    def activate(_connection, _sender, _path, _interface, _method, _parameters, call):
        open_backup()
        call.return_value(None)

    def registered(bus, result):
        try:
            bus.call_finish(result)
        except GLib.Error:
            pass

    def watcher_appeared(bus, name, _owner):
        bus.call(name, '/StatusNotifierWatcher', 'org.kde.StatusNotifierWatcher', 'RegisterStatusNotifierItem',
                 GLib.Variant('(s)', (bus.get_unique_name(),)), None, Gio.DBusCallFlags.NONE, 5000, None, registered)

    def check_worker():
        if os.getppid() != worker:
            loop.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    exported = connection.register_object('/StatusNotifierItem', node.interfaces[0], activate,
                                          lambda *_args: properties.get(_args[-1]), None)
    watched = Gio.bus_watch_name_on_connection(connection, 'org.kde.StatusNotifierWatcher',
                                              Gio.BusNameWatcherFlags.NONE, watcher_appeared, None)
    GLib.timeout_add_seconds(1, check_worker)
    loop.run()
    Gio.bus_unwatch_name(watched)
    connection.unregister_object(exported)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
