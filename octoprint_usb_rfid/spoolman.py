"""Small Spoolman REST client, configured from the OctoPrint-Spoolman plugin."""
import json
import re

import requests


class SpoolmanError(Exception):
    pass


class SpoolmanClient:
    def __init__(self, url, verify=True, headers=None, timeout=5):
        if not url:
            raise SpoolmanError("Spoolman URL is not set in the Spoolman plugin settings")
        self.api = url.rstrip("/") + "/api/v1"
        self.verify = verify
        self.headers = headers or {}
        self.timeout = timeout

    def _request(self, method, path, **kwargs):
        try:
            return requests.request(method, self.api + path, verify=self.verify,
                                    headers=self.headers, timeout=self.timeout, **kwargs)
        except requests.RequestException as e:
            raise SpoolmanError("cannot reach Spoolman: {}".format(e))

    @staticmethod
    def _is_missing_route(resp):
        """FastAPI answers unknown routes with {"detail": "Not Found"}."""
        if resp.status_code not in (404, 405):
            return False
        try:
            return resp.json().get("detail") in ("Not Found", "Method Not Allowed")
        except ValueError:
            return True

    @staticmethod
    def _message(resp):
        try:
            body = resp.json()
            return body.get("message") or body.get("detail") or resp.text
        except ValueError:
            return resp.text or "HTTP {}".format(resp.status_code)

    def scan(self, uid, reader_id, name):
        """Report a scan (Spoolman >= 0.27). Returns the result dict, or None if
        this Spoolman version has no tag API."""
        resp = self._request("POST", "/tag/scan",
                             json={"uid": uid, "reader_id": reader_id, "name": name})
        if self._is_missing_route(resp):
            return None
        if resp.status_code != 200:
            raise SpoolmanError("tag scan failed: {}".format(self._message(resp)))
        return resp.json()

    def link_tag(self, spool_id, uid):
        """Link a tag UID to a spool (Spoolman >= 0.27).

        Returns False if this Spoolman version has no tag API, True otherwise
        (including when the tag was already linked to this spool).
        """
        resp = self._request("POST", "/spool/{}/tag".format(int(spool_id)), json={"uid": uid})
        if self._is_missing_route(resp):
            return False
        if resp.status_code == 409:
            try:
                body = resp.json()
            except ValueError:
                body = {}
            if str(body.get("spool_id")) == str(spool_id):
                return True
            other = body.get("spool_id") or body.get("filament_id")
            raise SpoolmanError("tag is already linked to {}".format(
                "spool #{}".format(other) if other else "another spool or filament"))
        if resp.status_code == 404:
            raise SpoolmanError("spool #{} does not exist in Spoolman".format(spool_id))
        if resp.status_code not in (200, 201):
            raise SpoolmanError("linking failed: {}".format(self._message(resp)))
        return True

    def add_uid_to_field(self, spool_id, field, uid):
        """Add a UID to the spool's UID extra field, keeping any UIDs already there."""
        spool = self.get_spool(spool_id)
        extra = spool.get("extra") or {}
        raw = extra.get(field)
        if uid in uid_list(raw or ""):
            return
        other = self.find_by_extra_field(field, uid)
        if other is not None:
            raise SpoolmanError("tag is already in spool #{}'s '{}' field".format(other, field))
        try:
            current = json.loads(raw) if raw else ""  # extra values are stored JSON-encoded
        except ValueError:
            current = raw
        try:
            as_list = json.loads(current) if isinstance(current, str) else current
        except ValueError:
            as_list = None
        if isinstance(as_list, list):  # keep a JSON list typed into the field as a list
            value = json.dumps([str(s) for s in as_list] + [uid])
        else:
            items = [s.strip() for s in UID_SEPARATORS.split(str(current or ""))]
            value = ", ".join([s for s in items if s] + [uid])
        # Spoolman replaces the whole extra dict on PATCH, so send every field back
        extra[field] = json.dumps(value)
        resp = self._request("PATCH", "/spool/{}".format(int(spool_id)), json={"extra": extra})
        if resp.status_code == 400:
            raise SpoolmanError("Spoolman rejected the update - is '{}' set up as a Text extra "
                                "field for spools? ({})".format(field, self._message(resp)))
        if resp.status_code != 200:
            raise SpoolmanError("could not update spool #{}: {}".format(spool_id, self._message(resp)))

    def get_spool(self, spool_id):
        resp = self._request("GET", "/spool/{}".format(int(spool_id)))
        if resp.status_code == 404:
            raise SpoolmanError("spool #{} does not exist in Spoolman".format(spool_id))
        if resp.status_code != 200:
            raise SpoolmanError("could not load spool #{}: {}".format(spool_id, self._message(resp)))
        return resp.json()

    def list_spools(self):
        resp = self._request("GET", "/spool")
        if resp.status_code != 200:
            raise SpoolmanError("could not list spools: {}".format(self._message(resp)))
        return resp.json()

    def find_by_extra_field(self, field, uid, logger=None):
        """Spool whose extra field `field` holds the UID, alone or in a list."""
        with_field = 0
        for spool in self.list_spools():
            val = (spool.get("extra") or {}).get(field)
            if not val:
                continue
            with_field += 1
            uids = uid_list(val)
            if logger:
                logger.debug("Spool #%s %s=%r -> %s", spool["id"], field, val, sorted(uids))
            if uid in uids:
                return spool["id"]
        if logger and not with_field:
            logger.warning("No spool has a value in extra field '%s' - check the UID extra "
                           "field setting matches the field key in Spoolman", field)
        return None


UID_SEPARATORS = re.compile(r"[,;\n]")
NOT_HEX = re.compile(r"[^0-9A-F]")


def normalize_uid(uid):
    uid = str(uid).strip().upper()
    if uid.startswith("0X"):
        uid = uid[2:]
    return NOT_HEX.sub("", uid)


def uid_list(val):
    """Set of normalized UIDs in an extra-field value.

    Accepts "04:AB,05CD", "04 AB; 05-CD", '["04AB", "05CD"]' and the same
    JSON-encoded the way Spoolman stores extra values.
    """
    for _ in range(2):  # Spoolman's JSON encoding, then a JSON list typed into a text field
        if not isinstance(val, str):
            break
        try:
            val = json.loads(val)
        except ValueError:
            break
    items = val if isinstance(val, list) else UID_SEPARATORS.split(str(val))
    return {u for u in (normalize_uid(item) for item in items) if u}


def spool_label(spool):
    """'#12 Vendor PLA Black (734 g)' style label for a Spoolman spool dict."""
    filament = spool.get("filament") or {}
    vendor = (filament.get("vendor") or {}).get("name")
    parts = ["#{}".format(spool.get("id"))]
    parts += [p for p in (vendor, filament.get("material"), filament.get("name")) if p]
    label = " ".join(parts)
    remaining = spool.get("remaining_weight")
    if remaining is not None:
        label += " ({:.0f} g)".format(remaining)
    return label
