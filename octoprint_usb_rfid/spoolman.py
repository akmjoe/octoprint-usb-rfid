"""Small Spoolman REST client, configured from the OctoPrint-Spoolman plugin."""
import json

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
        """Link a tag UID to a spool (Spoolman >= 0.27)."""
        resp = self._request("POST", "/spool/{}/tag".format(int(spool_id)), json={"uid": uid})
        if self._is_missing_route(resp):
            raise SpoolmanError("this Spoolman version cannot link tags - update Spoolman to 0.27 or newer")
        if resp.status_code == 409:
            try:
                other = resp.json().get("spool_id") or resp.json().get("filament_id")
            except ValueError:
                other = None
            raise SpoolmanError("tag is already linked to {}".format(
                "spool #{}".format(other) if other else "another spool or filament"))
        if resp.status_code not in (200, 201):
            raise SpoolmanError("linking failed: {}".format(self._message(resp)))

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

    def find_by_extra_field(self, field, uid):
        """Legacy lookup: spool whose extra field `field` holds the UID."""
        for spool in self.list_spools():
            val = (spool.get("extra") or {}).get(field)
            if not val:
                continue
            try:
                val = json.loads(val)  # extra values are stored JSON-encoded
            except ValueError:
                pass
            if normalize_uid(str(val)) == uid:
                return spool["id"]
        return None


def normalize_uid(uid):
    return "".join(c for c in uid if c.isalnum()).upper()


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
