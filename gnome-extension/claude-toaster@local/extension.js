// Exposes the focused window's pid and title on the session bus:
//   gdbus call --session --dest org.gnome.Shell --object-path /org/claude/Toaster \
//     --method org.claude.Toaster.FocusedWindow
// Read-only; nothing else is exposed.
import Gio from 'gi://Gio';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const IFACE = `
<node>
  <interface name="org.claude.Toaster">
    <method name="FocusedWindow">
      <arg type="u" direction="out" name="pid"/>
      <arg type="s" direction="out" name="title"/>
      <arg type="s" direction="out" name="wmclass"/>
    </method>
  </interface>
</node>`;

export default class ClaudeToasterExtension extends Extension {
    enable() {
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE, this);
        this._dbus.export(Gio.DBus.session, '/org/claude/Toaster');
    }

    disable() {
        this._dbus?.unexport();
        this._dbus = null;
    }

    FocusedWindow() {
        const w = global.display.focus_window;
        if (!w)
            return [0, '', ''];
        return [w.get_pid() || 0, w.get_title() || '', w.get_wm_class() || ''];
    }
}
