import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const SERVICE_NAME = 'org.cliptray.GnomeClipboard';
const OBJECT_PATH = '/org/cliptray/GnomeClipboard';
const INTERFACE_NAME = 'org.cliptray.ClipTray.GnomeClipboard1';
const PREFERRED_FORMATS = ['text/plain;charset=utf-8', 'text/plain', 'UTF8_STRING'];

const INTERFACE_XML = `<node>
  <interface name="${INTERFACE_NAME}">
    <method name="GetClipboardText">
      <arg type="s" name="text" direction="out"/>
    </method>
    <method name="SetClipboardText">
      <arg type="s" name="text" direction="in"/>
      <arg type="b" name="ok" direction="out"/>
    </method>
    <signal name="ClipboardTextChanged">
      <arg type="s" name="text"/>
    </signal>
  </interface>
</node>`;

function getClipboardSelectionType() {
    const enumType = Meta.SelectionType ?? {};
    return enumType.CLIPBOARD ?? enumType.SELECTION_CLIPBOARD ?? 1;
}

export default class ClipTrayBridgeExtension extends Extension {
    enable() {
        this._selection = null;
        this._ownerChangedId = 0;
        this._dbusConnection = Gio.DBus.session;
        this._dbusNodeInfo = Gio.DBusNodeInfo.new_for_xml(INTERFACE_XML);
        this._dbusRegistrationId = this._dbusConnection.register_object(
            OBJECT_PATH,
            this._dbusNodeInfo.interfaces[0],
            this._handleMethodCall.bind(this),
            null,
            null
        );
        this._dbusNameOwnerId = Gio.bus_own_name_on_connection(
            this._dbusConnection,
            SERVICE_NAME,
            Gio.BusNameOwnerFlags.REPLACE,
            null,
            null
        );
        this._setupSelectionListener();
    }

    disable() {
        if (this._ownerChangedId && this._selection) {
            this._selection.disconnect(this._ownerChangedId);
            this._ownerChangedId = 0;
        }
        if (this._dbusRegistrationId && this._dbusConnection) {
            this._dbusConnection.unregister_object(this._dbusRegistrationId);
            this._dbusRegistrationId = 0;
        }
        if (this._dbusNameOwnerId) {
            Gio.bus_unown_name(this._dbusNameOwnerId);
            this._dbusNameOwnerId = 0;
        }
        this._selection = null;
        this._dbusConnection = null;
        this._dbusNodeInfo = null;
    }

    _setupSelectionListener() {
        try {
            const display = Shell.Global.get().get_display();
            const selection = display?.get_selection?.();
            if (!selection)
                return;
            this._selection = selection;
            this._ownerChangedId = selection.connect('owner-changed', (_sel, selectionType) => {
                if (Number(selectionType) !== getClipboardSelectionType())
                    return;
                this._readClipboardText(text => {
                    if (text && this._dbusConnection) {
                        this._dbusConnection.emit_signal(
                            null,
                            OBJECT_PATH,
                            INTERFACE_NAME,
                            'ClipboardTextChanged',
                            new GLib.Variant('(s)', [text])
                        );
                    }
                });
            });
        } catch (error) {
            log(`[cliptray-gnome] Failed to attach selection listener: ${error}`);
        }
    }

    _handleMethodCall(_connection, _sender, _objectPath, _interfaceName, methodName, parameters, invocation) {
        if (methodName === 'GetClipboardText') {
            this._readClipboardText(text => {
                invocation.return_value(new GLib.Variant('(s)', [text ?? '']));
            });
            return;
        }

        if (methodName === 'SetClipboardText') {
            const [text] = parameters.deepUnpack();
            const ok = this._setClipboardText(typeof text === 'string' ? text : '');
            invocation.return_value(new GLib.Variant('(b)', [ok]));
        }
    }

    _readClipboardText(onDone) {
        if (!this._selection) {
            this._setupSelectionListener();
            if (!this._selection) {
                onDone('');
                return;
            }
        }

        const selectionType = getClipboardSelectionType();
        const available = this._selection.get_mimetypes(selectionType) ?? [];
        const chosenFormat = PREFERRED_FORMATS.find(fmt => available.includes(fmt));
        if (!chosenFormat) {
            onDone('');
            return;
        }

        const output = Gio.MemoryOutputStream.new_resizable();
        this._selection.transfer_async(
            selectionType,
            chosenFormat,
            -1,
            output,
            null,
            (_selection, result) => {
                try {
                    this._selection.transfer_finish(result);
                    const bytes = output.steal_as_bytes()?.toArray?.() ?? [];
                    if (bytes.length === 0) {
                        onDone('');
                        return;
                    }
                    const text = new TextDecoder().decode(Uint8Array.from(bytes));
                    onDone(text);
                } catch (_error) {
                    onDone('');
                }
            }
        );
    }

    _setClipboardText(text) {
        if (!this._selection)
            this._setupSelectionListener();
        if (!this._selection || !text)
            return false;

        try {
            const bytes = new TextEncoder().encode(text);
            const source = Meta.SelectionSourceMemory.new('text/plain;charset=utf-8', GLib.Bytes.new(bytes));
            this._selection.set_owner(getClipboardSelectionType(), source);
            return true;
        } catch (error) {
            log(`[cliptray-gnome] SetClipboardText failed: ${error}`);
            return false;
        }
    }
}
