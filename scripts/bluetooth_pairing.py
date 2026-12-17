"""Native BlueZ pairing prompts shared by Settings and bar controls."""
from gi.repository import Gio, GLib, Gtk

AGENT_XML = '''<node><interface name="org.bluez.Agent1">
<method name="Release"/>
<method name="RequestPinCode"><arg type="o" direction="in"/><arg type="s" direction="out"/></method>
<method name="DisplayPinCode"><arg type="o" direction="in"/><arg type="s" direction="in"/></method>
<method name="RequestPasskey"><arg type="o" direction="in"/><arg type="u" direction="out"/></method>
<method name="DisplayPasskey"><arg type="o" direction="in"/><arg type="u" direction="in"/><arg type="q" direction="in"/></method>
<method name="RequestConfirmation"><arg type="o" direction="in"/><arg type="u" direction="in"/></method>
<method name="RequestAuthorization"><arg type="o" direction="in"/></method>
<method name="AuthorizeService"><arg type="o" direction="in"/><arg type="s" direction="in"/></method>
<method name="Cancel"/>
</interface></node>'''


class BluetoothAgent:
    def __init__(self, app):
        self.app = app
        self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        self.path = '/org/kanso_os/SettingsAgent'
        self.pending = None
        info = Gio.DBusNodeInfo.new_for_xml(AGENT_XML).interfaces[0]
        self.owner = self.bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', 'GetNameOwner', GLib.Variant('(s)', ('org.bluez',)), None, Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
        self.registration = self.bus.register_object(self.path, info, self.method, None, None)
        try:
            self.bus.call_sync('org.bluez', '/org/bluez', 'org.bluez.AgentManager1', 'RegisterAgent',
                               GLib.Variant('(os)', (self.path, 'KeyboardDisplay')), None, Gio.DBusCallFlags.NONE, 5000, None)
        except Exception:
            if getattr(self, 'registration', None):
                self.bus.unregister_object(self.registration)
                self.registration = 0
            raise

    def method(self, _, sender, path, interface, method, parameters, invocation):
        if sender != self.owner:
            invocation.return_dbus_error('org.bluez.Error.Rejected', 'Only the Bluetooth service may request pairing.')
            return
        values = parameters.unpack()
        if method in {'Release', 'Cancel'}:
            if self.pending:
                dialog, pending = self.pending
                self.pending = None
                pending.return_dbus_error('org.bluez.Error.Canceled', 'Pairing canceled')
                dialog.destroy()
            invocation.return_value(None)
            return
        if method in {'DisplayPinCode', 'DisplayPasskey'}:
            code = values[1] if method == 'DisplayPinCode' else f'{values[1]:06d}'
            self.app.notice(f'Enter {code} on your Bluetooth device to finish pairing.')
            invocation.return_value(None)
            return
        entry = Gtk.Entry(placeholder_text='PIN or passkey') if method in {'RequestPinCode', 'RequestPasskey'} else None
        description = f'Does {getattr(self.app, "pairing_device", "your device")} show {values[1]:06d}?'  if method == 'RequestConfirmation' else f'Allow {getattr(self.app, "pairing_device", "this device")} to pair and connect?' if entry is None else 'Enter the PIN or passkey shown on your device.'
        def accepted(dialog):
            try:
                if method == 'RequestPinCode':
                    result = GLib.Variant('(s)', (entry.get_text(),))
                elif method == 'RequestPasskey':
                    value = int(entry.get_text())
                    if not 0 <= value <= 999999:
                        raise ValueError()
                    result = GLib.Variant('(u)', (value,))
                else:
                    result = None
                self.pending = None
                invocation.return_value(result)
                dialog.destroy()
            except ValueError:
                self.app.notice('Enter a numeric Bluetooth passkey with up to six digits.', error=True)
        dialog = self.app.dialog('Bluetooth pairing', 'Confirm', [entry] if entry else [], accepted, description)
        self.pending = dialog, invocation
        def cancelled(_, response):
            if response != Gtk.ResponseType.ACCEPT and self.pending:
                self.pending = None
                invocation.return_dbus_error('org.bluez.Error.Rejected', 'Pairing declined')
        dialog.connect('response', cancelled)

    def close(self):
        if self.pending:
            dialog, invocation = self.pending
            self.pending = None
            invocation.return_dbus_error('org.bluez.Error.Canceled', 'Bluetooth controls closed')
            dialog.destroy()
        try:
            self.bus.call_sync('org.bluez', '/org/bluez', 'org.bluez.AgentManager1', 'UnregisterAgent', GLib.Variant('(o)', (self.path,)), None, Gio.DBusCallFlags.NONE, 3000, None)
        except Exception:
            pass
        if getattr(self, 'registration', None):
            self.bus.unregister_object(self.registration)
            self.registration = 0

