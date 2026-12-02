"""OctoPrint USB RFID: tap an NFC tag on a USB reader to select a Spoolman spool.

Reads NTAG tags with an ACR122U (PC/SC) or a PN532 on a USB serial adapter,
finds the matching Spoolman spool, and sets it as the active spool of the
OctoPrint-Spoolman plugin.
"""
import importlib.util
import os
import re
import socket
import threading
import time
import warnings

import flask
import octoprint.plugin
from octoprint.access.permissions import Permissions
from octoprint.events import Events

from .readers import Pn532Reader, PcscReader, list_serial_ports
from .spoolman import SpoolmanClient, SpoolmanError, normalize_uid, spool_label
from .tags import decode_records, describe_records, spool_id_from_records

SPOOLMAN_PLUGIN = "Spoolman"
READER_SETTINGS = ("enabled", "backend", "pcsc_reader", "keep_buzzer", "pn532_device")


def feedback_gcode_lines(script):
    """The G-code lines in a feedback setting, without blank and comment-only lines."""
    lines = (line.strip() for line in (script or "").splitlines())
    return [line for line in lines if line and not line.startswith(";")]


class UsbRfidPlugin(
    octoprint.plugin.StartupPlugin,
    octoprint.plugin.ShutdownPlugin,
    octoprint.plugin.SettingsPlugin,
    octoprint.plugin.TemplatePlugin,
    octoprint.plugin.AssetPlugin,
    octoprint.plugin.SimpleApiPlugin,
):
    def initialize(self):
        self._reader = None
        self._reader_lock = threading.Lock()
        self._status = {"state": "stopped", "detail": ""}
        self._last_scan = None

    # ------------------------------------------------------------------
    # Settings / UI
    # ------------------------------------------------------------------

    def get_settings_defaults(self):
        return {
            "enabled": True,
            "backend": "pcsc",          # "pcsc" (ACR122U) or "pn532"
            "pcsc_reader": "",          # substring of reader name; "" = first reader
            "keep_buzzer": False,
            "pn532_device": "",         # e.g. /dev/serial/by-id/usb-Silicon_Labs_CP2102...
            "tool": 0,                  # tool to assign; -1 = ask when there are several
            "block_while_printing": True,
            "use_tag_api": True,        # Spoolman >= 0.27 tag links
            "uid_field": "nfc_uid",     # legacy: spool extra field holding the UID ("" = off)
            "blocklisted_port": "",     # internal: port we added to OctoPrint's serial blocklist
            # G-code sent to the printer after a tap, e.g. "M300 S1500 P150" ("" = nothing)
            "gcode_spool_set": "",
            "gcode_unknown_tag": "",
            "gcode_error": "",
        }

    def on_settings_save(self, data):
        octoprint.plugin.SettingsPlugin.on_settings_save(self, data)
        if any(key in data for key in READER_SETTINGS):
            threading.Thread(target=self._start_reader, daemon=True).start()

    def get_template_configs(self):
        return [
            {"type": "settings", "custom_bindings": True},
            {"type": "generic", "template": "usb_rfid_dialog.jinja2", "custom_bindings": True},
        ]

    def is_template_autoescaped(self):
        return True

    def get_assets(self):
        return {"js": ["js/usb_rfid.js"]}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_after_startup(self):
        self._start_reader()

    def on_shutdown(self):
        with self._reader_lock:
            self._stop_reader_locked()

    def _stop_reader_locked(self):
        if self._reader is not None:
            self._reader.stop()
            self._reader.join(timeout=10)
            self._reader = None

    def _start_reader(self):
        with self._reader_lock:
            self._stop_reader_locked()
            if not self._settings.get_boolean(["enabled"]):
                self._update_serial_blocklist(None)
                self._set_status("disabled", "")
                return

            if self._settings.get(["backend"]) == "pn532":
                device = self._settings.get(["pn532_device"]) or ""
                problem = self._printer_port_conflict(device)
                if problem:
                    self._set_status("error", problem)
                    return
                self._update_serial_blocklist(device)
                self._reader = Pn532Reader(self._logger, self._on_tag, self._on_reader_status,
                                           device=device)
            else:
                self._update_serial_blocklist(None)
                self._reader = PcscReader(self._logger, self._on_tag, self._on_reader_status,
                                          reader_filter=self._settings.get(["pcsc_reader"]),
                                          keep_buzzer=self._settings.get_boolean(["keep_buzzer"]))
            self._reader.start()

    def _on_reader_status(self, state, detail):
        if state == "connected" and self._settings.get(["backend"]) == "pn532":
            # The adapter may have been plugged in after start-up
            self._update_serial_blocklist(self._settings.get(["pn532_device"]))
        self._set_status(state, detail)

    def _set_status(self, state, detail):
        self._status = {"state": state, "detail": detail}
        self._send("status", **self._status)

    # ------------------------------------------------------------------
    # Keeping the PN532 adapter and the printer apart
    # ------------------------------------------------------------------

    def _printer_ports(self):
        ports = set()
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                _, port, _, _ = self._printer.get_current_connection()
            if port:
                ports.add(port)
        except Exception:
            pass
        for path in (["serial", "port"],  # OctoPrint 1.x
                     ["printerConnection", "preferred", "parameters", "port"]):  # 2.x
            try:
                port = self._settings.global_get(path)
            except Exception:
                port = None
            if port and port != "AUTO":
                ports.add(port)
        return {os.path.realpath(p) for p in ports}

    def _printer_port_conflict(self, device):
        if device and os.path.exists(device) and os.path.realpath(device) in self._printer_ports():
            return ("{} is the printer's serial port. Select the PN532 adapter instead "
                    "in the USB RFID settings.".format(device))
        return None

    def _blocklist_path(self):
        if self._plugin_manager.get_plugin_info("serial_connector", require_enabled=False):
            return ["plugins", "serial_connector", "blocklistedPorts"]  # OctoPrint 2.x
        return ["serial", "blacklistedPorts"]  # OctoPrint 1.x

    def _update_serial_blocklist(self, device):
        """Keep OctoPrint's serial port auto-detection away from the PN532 adapter.

        Only the entry this plugin added is ever removed again.
        """
        try:
            path = self._blocklist_path()
            current = list(self._settings.global_get(path) or [])
            ours = self._settings.get(["blocklisted_port"]) or ""
            if device and not os.path.exists(device):
                return  # PN532 selected but unplugged right now: keep the old entry
            target = os.path.realpath(device) if device else ""
            if target == ours:
                return
            new = [p for p in current if p != ours]
            new_ours = ""
            if target and target not in new:
                new.append(target)
                new_ours = target
            if new != current:
                self._settings.global_set(path, new)
                self._logger.info("OctoPrint serial port blocklist is now %s", new)
            self._settings.set(["blocklisted_port"], new_ours)
            self._settings.save()
        except Exception:
            self._logger.exception("Could not update OctoPrint's serial port blocklist")

    # ------------------------------------------------------------------
    # Spoolman
    # ------------------------------------------------------------------

    def _spoolman_plugin(self):
        info = self._plugin_manager.get_plugin_info(SPOOLMAN_PLUGIN, require_enabled=True)
        if info is None or info.implementation is None:
            raise SpoolmanError("the OctoPrint-Spoolman plugin is not installed or is disabled")
        return info.implementation

    def _spoolman_client(self):
        settings = self._spoolman_plugin()._settings
        verify = False
        if settings.get_boolean(["isSpoolmanCertVerifyEnabled"]):
            verify = settings.get(["spoolmanCertPemPath"]) or True
        headers = {}
        if settings.get_boolean(["isSpoolmanApiKeyEnabled"]):
            header, key = settings.get(["spoolmanApiKeyHeader"]), settings.get(["spoolmanApiKey"])
            if header and key:
                headers[header] = key
        return SpoolmanClient(settings.get(["spoolmanUrl"]), verify=verify, headers=headers)

    def _set_active_spool(self, tool, spool_id):
        """Select a spool exactly the way OctoPrint-Spoolman's own UI does
        (its POST /plugin/Spoolman/self/spool handler)."""
        plugin = self._spoolman_plugin()
        selected = dict(plugin._settings.get(["selectedSpoolIds"]) or {})
        selected[tool] = {"spoolId": str(spool_id)}
        plugin._settings.set(["selectedSpoolIds"], selected)
        plugin._settings.save()
        event = getattr(Events, "PLUGIN_SPOOLMAN_SPOOL_SELECTED", "plugin_Spoolman_spool_selected")
        self._event_bus.fire(event, {"toolIdx": tool, "spoolId": str(spool_id)})

    def _extruder_count(self):
        try:
            return int(self._printer_profile_manager.get_current_or_default()["extruder"]["count"])
        except Exception:
            return 1

    @staticmethod
    def _reader_id():
        host = re.sub(r"[^A-Za-z0-9._:-]", "-", socket.gethostname())
        return ("octoprint-" + host)[:64]

    # ------------------------------------------------------------------
    # Tag handling
    # ------------------------------------------------------------------

    def _on_tag(self, uid, ndef_bytes):
        """Called from the reader thread once per tap."""
        uid = normalize_uid(uid)
        records = decode_records(ndef_bytes)
        self._last_scan = {"uid": uid, "records": describe_records(records), "time": time.time()}
        self._logger.info("Tag %s scanned, NDEF: %s", uid, self._last_scan["records"] or "none")
        self._send("scan", **self._last_scan)

        try:
            client = self._spoolman_client()
        except SpoolmanError as e:
            return self._error(str(e))

        spool_id = spool_id_from_records(records)

        field = (self._settings.get(["uid_field"]) or "").strip()
        tag_api = self._settings.get_boolean(["use_tag_api"])
        lookup_error = None
        if tag_api:
            try:
                result = client.scan(uid, self._reader_id(), "OctoPrint")
            except SpoolmanError as e:
                self._logger.warning("Spoolman tag lookup failed: %s", e)
                lookup_error = str(e)
                result = {}
            if result is None:
                tag_api = False  # Spoolman older than 0.27
            elif spool_id is None:
                spool_id = result.get("matched_spool_id")
                if spool_id is None and result.get("matched_filament_id"):
                    return self._error("Tag {} is linked to filament #{} in Spoolman, not to a spool."
                                       .format(uid, result["matched_filament_id"]))

        if spool_id is None and field:
            try:
                spool_id = client.find_by_extra_field(field, uid, self._logger)
            except SpoolmanError as e:
                self._logger.warning("Spoolman extra field lookup failed: %s", e)
                lookup_error = str(e)

        if spool_id is None and lookup_error:
            # Don't offer to link a tag we couldn't actually look up
            return self._error("Could not look up tag {}: {}".format(uid, lookup_error))
        if spool_id is None:
            self._logger.info("Tag %s is not linked to a spool", uid)
            # Without the tag API, linking adds the UID to the extra field
            self._send("unknown_tag", uid=uid, can_link=tag_api or bool(field))
            self._send_feedback_gcode("gcode_unknown_tag")
            return

        self._activate(client, int(spool_id))

    def _activate(self, client, spool_id, tool=None):
        """Make spool_id the active spool. Returns an error string or None."""
        try:
            spool = client.get_spool(spool_id)
        except SpoolmanError as e:
            return self._error(str(e))
        label = spool_label(spool)

        if self._settings.get_boolean(["block_while_printing"]) and self._printer.is_printing():
            return self._error("Not changing the spool to {} while printing. Pause the print first."
                               .format(label))

        if tool is None:
            tool = self._settings.get_int(["tool"])
            if tool is None or tool < 0:
                count = self._extruder_count()
                if count > 1:
                    self._send("choose_tool", spool_id=spool_id, label=label, tools=count)
                    return None
                tool = 0

        try:
            self._set_active_spool(int(tool), spool_id)
        except SpoolmanError as e:
            return self._error(str(e))
        self._logger.info("Active spool for tool %s set to %s", tool, label)
        self._send("spool_set", tool=int(tool), spool_id=spool_id, label=label)
        self._send_feedback_gcode("gcode_spool_set")
        return None

    def _send(self, msg_type, **data):
        data["type"] = msg_type
        self._plugin_manager.send_plugin_message(self._identifier, data)

    def _error(self, message):
        self._logger.warning(message)
        self._send("error", message=message)
        self._send_feedback_gcode("gcode_error")
        return message

    def _send_feedback_gcode(self, setting):
        """Send the G-code configured for this outcome, for example an M300 beep."""
        lines = feedback_gcode_lines(self._settings.get([setting]))
        if not lines:
            return
        if not self._printer.is_operational():
            self._logger.debug("Printer not connected, not sending %s", setting)
            return
        try:
            self._printer.commands(lines, tags={"source:plugin", "plugin:usb_rfid"})
        except Exception:
            self._logger.exception("Could not send %s to the printer", setting)

    # ------------------------------------------------------------------
    # Simple API
    # ------------------------------------------------------------------

    def is_api_protected(self):
        return True

    def get_api_commands(self):
        return {
            "link": ["uid", "spool_id"],     # link tag to spool in Spoolman, then activate
            "activate": ["spool_id", "tool"],
            "restart": [],
        }

    def on_api_command(self, command, data):
        if command == "restart":
            if not Permissions.SETTINGS.can():
                flask.abort(403)
            threading.Thread(target=self._start_reader, daemon=True).start()
            return flask.jsonify(ok=True)

        if not Permissions.CONTROL.can():
            flask.abort(403)
        try:
            spool_id = int(data["spool_id"])
            tool = data.get("tool")
            tool = None if tool is None or tool == "" else int(tool)
            client = self._spoolman_client()
            if command == "link":
                self._link(client, spool_id, normalize_uid(str(data["uid"])))
        except (ValueError, TypeError):
            return flask.make_response(flask.jsonify(error="invalid spool or tool"), 400)
        except SpoolmanError as e:
            return flask.make_response(flask.jsonify(error=str(e)), 400)

        error = self._activate(client, spool_id, tool=tool)
        if error:
            return flask.make_response(flask.jsonify(error=error), 400)
        return flask.jsonify(ok=True)

    def _link(self, client, spool_id, uid):
        """Link with Spoolman's tag API, or add the UID to the extra field
        when the API is turned off or Spoolman is older than 0.27."""
        if self._settings.get_boolean(["use_tag_api"]) and client.link_tag(spool_id, uid):
            self._logger.info("Linked tag %s to spool #%s", uid, spool_id)
            return
        field = (self._settings.get(["uid_field"]) or "").strip()
        if not field:
            raise SpoolmanError("this Spoolman version cannot link tags - update Spoolman to "
                                "0.27 or newer, or set a UID extra field in the plugin settings")
        client.add_uid_to_field(spool_id, field, uid)
        self._logger.info("Added tag %s to spool #%s's '%s' field", uid, spool_id, field)

    def on_api_get(self, request):
        if not Permissions.STATUS.can():
            flask.abort(403)

        if request.values.get("spools"):
            try:
                spools = [s for s in self._spoolman_client().list_spools() if not s.get("archived")]
            except SpoolmanError as e:
                return flask.make_response(flask.jsonify(error=str(e)), 400)
            spools.sort(key=lambda s: s.get("id", 0))
            return flask.jsonify(spools=[{"id": s["id"], "label": spool_label(s)} for s in spools])

        try:
            self._spoolman_plugin()
            spoolman_plugin = True
        except SpoolmanError:
            spoolman_plugin = False
        return flask.jsonify(
            status=self._status,
            last_scan=self._last_scan,
            ports=list_serial_ports(),
            printer_ports=sorted(self._printer_ports()),
            spoolman_plugin=spoolman_plugin,
            pyscard=importlib.util.find_spec("smartcard") is not None,
        )

    # ------------------------------------------------------------------
    # Software update
    # ------------------------------------------------------------------

    def get_update_information(self):
        return {
            "usb_rfid": {
                "displayName": "USB RFID",
                "displayVersion": self._plugin_version,
                "type": "github_release",
                "user": "akmjoe",
                "repo": "octoprint-usb-rfid",
                "current": self._plugin_version,
                "pip": "https://github.com/akmjoe/octoprint-usb-rfid/archive/{target_version}.zip",
            }
        }


__plugin_name__ = "USB RFID"
__plugin_pythoncompat__ = ">=3.7,<4"


def __plugin_load__():
    global __plugin_implementation__
    __plugin_implementation__ = UsbRfidPlugin()

    global __plugin_hooks__
    __plugin_hooks__ = {
        "octoprint.plugin.softwareupdate.check_config": __plugin_implementation__.get_update_information,
    }
