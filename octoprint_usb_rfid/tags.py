"""Decoding of NTAG memory / NDEF messages into a Spoolman spool ID."""
import json
import logging
import re

import ndef

log = logging.getLogger(__name__)

# Spoolman's own label formats: "web+spoolman:s-12" and "http://host/spool/show/12"
SPOOLMAN_RE = re.compile(r"(?:web\+spoolman:s-|/spool/show/)(\d+)", re.I)


def extract_ndef(mem):
    """Return the NDEF message (TLV type 0x03) from NTAG user memory, or None."""
    i = 0
    while i < len(mem):
        t = mem[i]
        if t == 0x00:  # NULL TLV
            i += 1
            continue
        if t == 0xFE or i + 1 >= len(mem):  # terminator TLV
            break
        length, hdr = mem[i + 1], 2
        if length == 0xFF:
            length, hdr = int.from_bytes(mem[i + 2:i + 4], "big"), 4
        if t == 0x03:
            return bytes(mem[i + hdr:i + hdr + length])
        i += hdr + length
    return None


def decode_records(raw):
    """Decode an NDEF message into ndeflib records; [] if empty or invalid."""
    if not raw:
        return []
    try:
        return list(ndef.message_decoder(raw, errors="relax"))
    except Exception as e:
        log.warning("Could not decode NDEF message: %s", e)
        return []


def spool_id_from_records(records):
    """Find a Spoolman spool ID in NDEF records, or None.

    Recognises a URI/Text record containing a Spoolman label link or a bare
    number, and a JSON record (e.g. OpenSpool) with "spool_id"/"spoolman_id".
    """
    for rec in records:
        text = None
        if isinstance(rec, ndef.UriRecord):
            text = rec.iri
        elif isinstance(rec, ndef.TextRecord):
            text = rec.text
        elif "json" in (rec.type or ""):
            try:
                obj = json.loads(rec.data)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            for key in ("spool_id", "spoolman_id"):
                if str(obj.get(key, "")).isdigit():
                    return int(obj[key])
            continue
        if text:
            m = SPOOLMAN_RE.search(text)
            if m:
                return int(m.group(1))
            if text.strip().isdigit():
                return int(text.strip())
    return None


def describe_records(records):
    """Short human-readable summary of NDEF records, for the UI and logs."""
    return [repr(rec) for rec in records]
