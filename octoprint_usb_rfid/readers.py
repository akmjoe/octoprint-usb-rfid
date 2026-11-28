"""Background threads that watch a USB NFC reader and report tag taps.

Each reader calls ``on_tag(uid, ndef_bytes)`` once per tap (the tag has to be
removed before the same tag is reported again) and ``on_status(state, detail)``
whenever its state changes. States: "starting", "waiting", "connected", "error".
"""
import glob
import os
import threading

from .tags import extract_ndef


class ReaderThread(threading.Thread):
    def __init__(self, logger, on_tag, on_status):
        super().__init__(daemon=True, name="usb_rfid_reader")
        self._logger = logger
        self._on_tag = on_tag
        self._on_status_cb = on_status
        self._stop_event = threading.Event()
        self._state = None

    def stop(self):
        self._stop_event.set()

    @property
    def stopped(self):
        return self._stop_event.is_set()

    def _status(self, state, detail=""):
        if (state, detail) == self._state:
            return
        self._state = (state, detail)
        if state == "error":
            self._logger.warning("Reader: %s", detail)
        else:
            self._logger.info("Reader %s %s", state, detail)
        self._on_status_cb(state, detail)

    def _tag(self, uid, ndef_bytes):
        try:
            self._on_tag(uid, ndef_bytes)
        except Exception:
            self._logger.exception("Error while handling tag %s", uid)


# --------------------------------------------------------------------------
# PC/SC readers: ACR122U, ACR1252U, ...
# --------------------------------------------------------------------------

APDU_GET_UID = [0xFF, 0xCA, 0x00, 0x00, 0x00]
APDU_BUZZER_OFF = [0xFF, 0x00, 0x52, 0x00, 0x00]  # ACR122U only


class PcscReader(ReaderThread):
    def __init__(self, logger, on_tag, on_status, reader_filter="", keep_buzzer=False):
        super().__init__(logger, on_tag, on_status)
        self._filter = (reader_filter or "").lower()
        self._keep_buzzer = keep_buzzer

    @staticmethod
    def _apdu(conn, cmd):
        data, sw1, sw2 = conn.transmit(cmd)
        if (sw1, sw2) != (0x90, 0x00):
            raise IOError("APDU {} failed: {:02X}{:02X}".format(bytes(cmd).hex(), sw1, sw2))
        return bytes(data)

    def _read_tag(self, conn):
        uid = self._apdu(conn, APDU_GET_UID).hex().upper()
        # READ BINARY returns 16 bytes (4 pages); page 3 is the capability container
        cc = self._apdu(conn, [0xFF, 0xB0, 0x00, 3, 0x10])[:4]
        size = cc[2] * 8 if cc[0] == 0xE1 else 144  # NTAG213 = 144 bytes
        mem, page = b"", 4
        while len(mem) < size:
            mem += self._apdu(conn, [0xFF, 0xB0, 0x00, page, 0x10])
            page += 4
        return uid, extract_ndef(mem[:size])

    def run(self):
        self._status("starting")
        try:
            from smartcard.Exceptions import CardConnectionException, NoCardException
            from smartcard.System import readers
        except ImportError:
            self._status("error", "pyscard is not installed - see the plugin README for ACR122U setup")
            return

        last_uid = None
        buzzer_done = False
        while not self.stopped:
            try:
                available = readers()
            except Exception as e:
                self._status("error", "PC/SC service not available (is pcscd installed and running?): {}".format(e))
                self._stop_event.wait(5)
                continue
            reader = next((r for r in available if self._filter in str(r).lower()), None)
            if reader is None:
                self._status("waiting", "no PC/SC reader found")
                self._stop_event.wait(2)
                continue
            self._status("connected", str(reader))

            conn = reader.createConnection()
            try:
                conn.connect()
            except (NoCardException, CardConnectionException):
                last_uid = None  # tag removed; allow re-scanning the same one
                self._stop_event.wait(0.3)
                continue
            except Exception as e:
                self._logger.debug("connect failed: %s", e)
                self._stop_event.wait(1)
                continue
            try:
                if not buzzer_done and not self._keep_buzzer:
                    try:
                        self._apdu(conn, APDU_BUZZER_OFF)
                    except Exception:
                        pass
                    buzzer_done = True
                uid, ndef_bytes = self._read_tag(conn)
            except Exception as e:
                self._logger.warning("Tag read failed: %s", e)
                self._stop_event.wait(0.5)
                continue
            finally:
                try:
                    conn.disconnect()
                except Exception:
                    pass

            if uid != last_uid:
                last_uid = uid
                self._tag(uid, ndef_bytes)
            self._stop_event.wait(0.3)


# --------------------------------------------------------------------------
# PN532 module on a USB serial adapter (UART/HSU mode), via nfcpy
# --------------------------------------------------------------------------

class Pn532Reader(ReaderThread):
    def __init__(self, logger, on_tag, on_status, device=""):
        super().__init__(logger, on_tag, on_status)
        self._device = device

    def _on_connect(self, tag):
        uid = bytes(tag.identifier).hex().upper()
        try:
            ndef_bytes = tag.ndef.octets if tag.ndef else b""
        except Exception as e:
            self._logger.warning("Could not read NDEF from %s: %s", uid, e)
            ndef_bytes = b""
        self._tag(uid, ndef_bytes)
        return True  # keep the tag "connected" so connect() waits for removal

    def _open(self, nfc):
        from nfc.clf import pn532, transport

        # nfcpy's own path syntax can't express /dev/serial/by-id/... names, so
        # build the device directly. Use the resolved /dev/ttyUSBx path: the
        # driver allows a Raspberry Pi more start-up time only for those.
        port = os.path.realpath(self._device)
        tty = transport.TTY(port)
        try:
            device = pn532.init(tty)
        except Exception:
            tty.close()
            raise
        device._path = port
        clf = nfc.ContactlessFrontend()
        clf.device = device
        return clf, port

    def run(self):
        self._status("starting")
        try:
            import nfc
        except ImportError as e:
            self._status("error", "nfcpy could not be loaded: {}".format(e))
            return
        if not self._device:
            self._status("error", "no PN532 serial device selected in the plugin settings")
            return

        rdwr = {"on-connect": self._on_connect, "targets": ["106A"], "beep-on-connect": False}
        while not self.stopped:
            if not os.path.exists(self._device):
                self._status("waiting", "{} is not plugged in".format(self._device))
                self._stop_event.wait(3)
                continue
            try:
                clf, port = self._open(nfc)
            except Exception as e:
                self._status("error", "could not open PN532 on {}: {} "
                                      "(check wiring and that both DIP switches are OFF)".format(self._device, e))
                self._stop_event.wait(5)
                continue
            self._status("connected", "{} on {}".format(clf.device, port))
            try:
                while not self.stopped:
                    # True after a tag was tapped and removed, False on a device
                    # error (e.g. unplugged), None when stopped.
                    if clf.connect(rdwr=rdwr, terminate=self._stop_event.is_set) is False:
                        self._status("error", "reader error on {}, reopening".format(port))
                        break
            finally:
                clf.close()
            self._stop_event.wait(1)


def list_serial_ports():
    """Serial ports for the settings dropdown, stable names first.

    Returns a list of {"path", "target"} where target is the /dev/tty* node.
    """
    ports, seen = [], set()
    for pattern in ("/dev/serial/by-id/*", "/dev/serial/by-path/*", "/dev/ttyUSB*", "/dev/ttyACM*"):
        for path in sorted(glob.glob(pattern)):
            target = os.path.realpath(path)
            if path in seen:
                continue
            seen.add(path)
            ports.append({"path": path, "target": target})
    return ports
