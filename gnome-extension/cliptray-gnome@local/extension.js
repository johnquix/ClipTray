import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const SERVICE_NAME = 'org.cliptray.GnomeClipboard';
const OBJECT_PATH = '/org/cliptray/GnomeClipboard';
const INTERFACE_NAME = 'org.cliptray.ClipTray.GnomeClipboard1';
const TEXT_FORMATS = ['text/plain;charset=utf-8', 'text/plain', 'UTF8_STRING'];
const IMAGE_FORMATS = ['image/png', 'image/jpeg', 'image/webp', 'image/bmp'];
const MAX_IMAGE_BYTES = 2 * 1024 * 1024;

const INTERFACE_XML = `<node>
  <interface name="${INTERFACE_NAME}">
    <method name="GetClipboardText">
      <arg type="s" name="text" direction="out"/>
    </method>
    <method name="SetClipboardText">
      <arg type="s" name="text" direction="in"/>
      <arg type="b" name="ok" direction="out"/>
    </method>
    <method name="GetClipboardImage">
      <arg type="ay" name="data" direction="out"/>
    </method>
    <method name="SetClipboardImage">
      <arg type="ay" name="data" direction="in"/>
      <arg type="s" name="mime" direction="in"/>
      <arg type="b" name="ok" direction="out"/>
    </method>
    <method name="PasteShortcut">
      <arg type="b" name="ok" direction="out"/>
    </method>
    <signal name="ClipboardTextChanged">
      <arg type="s" name="text"/>
    </signal>
    <signal name="ClipboardImageChanged">
      <arg type="ay" name="data"/>
    </signal>
  </interface>
</node>`;

function getClipboardSelectionType() {
    const enumType = Meta.SelectionType ?? {};
    return enumType.CLIPBOARD ?? enumType.SELECTION_CLIPBOARD ?? 1;
}

function toBytes(value) {
    if (value instanceof GLib.Variant)
        return toBytes(value.deepUnpack());
    if (value instanceof GLib.Bytes)
        return value.toArray();
    if (value instanceof Uint8Array)
        return value;
    if (Array.isArray(value))
        return Uint8Array.from(value);
    return null;
}

export default class ClipTrayBridgeExtension extends Extension {
    enable() {
        this._selection = null;
        this._ownerChangedId = 0;
        this._pasteTimeoutId = 0;
        this._virtualKeyboard = null;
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
        if (this._pasteTimeoutId) {
            GLib.Source.remove(this._pasteTimeoutId);
            this._pasteTimeoutId = 0;
        }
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
        this._virtualKeyboard = null;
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
                this._broadcastCurrentClipboard();
            });
        } catch (error) {
            log(`[cliptray-gnome] Failed to attach selection listener: ${error}`);
        }
    }

    _broadcastCurrentClipboard() {
        if (!this._selection || !this._dbusConnection)
            return;

        const selectionType = getClipboardSelectionType();
        const available = this._selection.get_mimetypes(selectionType) ?? [];

        if (TEXT_FORMATS.some(fmt => available.includes(fmt))) {
            this._readClipboardBytes(TEXT_FORMATS, bytes => {
                if (!bytes || bytes.length === 0 || !this._dbusConnection)
                    return;
                const text = new TextDecoder().decode(bytes);
                if (text) {
                    this._dbusConnection.emit_signal(
                        null,
                        OBJECT_PATH,
                        INTERFACE_NAME,
                        'ClipboardTextChanged',
                        new GLib.Variant('(s)', [text])
                    );
                }
            });
            return;
        }

        if (IMAGE_FORMATS.some(fmt => available.includes(fmt))) {
            this._readClipboardBytes(IMAGE_FORMATS, bytes => {
                if (!bytes || bytes.length === 0 || bytes.length > MAX_IMAGE_BYTES || !this._dbusConnection)
                    return;
                this._dbusConnection.emit_signal(
                    null,
                    OBJECT_PATH,
                    INTERFACE_NAME,
                    'ClipboardImageChanged',
                    new GLib.Variant('(ay)', [bytes])
                );
            });
        }
    }

    _handleMethodCall(_connection, _sender, _objectPath, _interfaceName, methodName, parameters, invocation) {
        if (methodName === 'GetClipboardText') {
            this._readClipboardBytes(TEXT_FORMATS, bytes => {
                const text = bytes && bytes.length > 0 ? new TextDecoder().decode(bytes) : '';
                invocation.return_value(new GLib.Variant('(s)', [text]));
            });
            return;
        }

        if (methodName === 'SetClipboardText') {
            const [text] = parameters.deepUnpack();
            const payload = typeof text === 'string' && text ? new TextEncoder().encode(text) : null;
            const ok = this._setClipboardBytes('text/plain;charset=utf-8', payload);
            invocation.return_value(new GLib.Variant('(b)', [ok]));
            return;
        }

        if (methodName === 'GetClipboardImage') {
            this._readClipboardBytes(IMAGE_FORMATS, bytes => {
                const out = bytes && bytes.length <= MAX_IMAGE_BYTES ? bytes : new Uint8Array(0);
                invocation.return_value(new GLib.Variant('(ay)', [out]));
            });
            return;
        }

        if (methodName === 'SetClipboardImage') {
            const [rawData, mime] = parameters.deepUnpack();
            const bytes = toBytes(rawData);
            const format = typeof mime === 'string' && mime ? mime : 'image/png';
            const ok = bytes && bytes.length <= MAX_IMAGE_BYTES
                ? this._setClipboardBytes(format, bytes)
                : false;
            invocation.return_value(new GLib.Variant('(b)', [ok]));
            return;
        }

        if (methodName === 'PasteShortcut') {
            const ok = this._schedulePasteShortcut();
            invocation.return_value(new GLib.Variant('(b)', [ok]));
        }
    }

    _readClipboardBytes(preferredFormats, onDone) {
        if (!this._selection) {
            this._setupSelectionListener();
            if (!this._selection) {
                onDone(null);
                return;
            }
        }

        const selectionType = getClipboardSelectionType();
        const available = this._selection.get_mimetypes(selectionType) ?? [];
        const chosenFormat = preferredFormats.find(fmt => available.includes(fmt));
        if (!chosenFormat) {
            onDone(null);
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
                    const raw = output.steal_as_bytes()?.toArray?.() ?? [];
                    onDone(raw.length > 0 ? Uint8Array.from(raw) : null);
                } catch (_error) {
                    onDone(null);
                }
            }
        );
    }

    _setClipboardBytes(format, bytes) {
        if (!this._selection)
            this._setupSelectionListener();
        if (!this._selection || !bytes || bytes.length === 0)
            return false;

        try {
            const source = Meta.SelectionSourceMemory.new(format, GLib.Bytes.new(bytes));
            this._selection.set_owner(getClipboardSelectionType(), source);
            return true;
        } catch (error) {
            log(`[cliptray-gnome] SetClipboard failed for ${format}: ${error}`);
            return false;
        }
    }

    _schedulePasteShortcut() {
        try {
            if (!this._virtualKeyboard) {
                const backend = global.stage?.context?.get_backend?.() ?? Clutter.get_default_backend();
                const seat = backend.get_default_seat();
                this._virtualKeyboard = seat.create_virtual_device(
                    Clutter.InputDeviceType.KEYBOARD_DEVICE
                );
            }
            if (this._pasteTimeoutId) {
                GLib.Source.remove(this._pasteTimeoutId);
                this._pasteTimeoutId = 0;
            }
            this._pasteTimeoutId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 40, () => {
                this._pasteTimeoutId = 0;
                this._emitCtrlV();
                return GLib.SOURCE_REMOVE;
            });
            return true;
        } catch (error) {
            log(`[cliptray-gnome] PasteShortcut failed: ${error}`);
            return false;
        }
    }

    _emitCtrlV() {
        if (!this._virtualKeyboard)
            return;
        let time = GLib.get_monotonic_time();
        const keyCtrl = Clutter.KEY_Control_L ?? 0xffe3;
        const keyV = Clutter.KEY_v ?? 0x0076;

        this._virtualKeyboard.notify_keyval(time++, keyCtrl, Clutter.KeyState.PRESSED);
        this._virtualKeyboard.notify_keyval(time++, keyV, Clutter.KeyState.PRESSED);
        this._virtualKeyboard.notify_keyval(time++, keyV, Clutter.KeyState.RELEASED);
        this._virtualKeyboard.notify_keyval(time++, keyCtrl, Clutter.KeyState.RELEASED);
    }
}
