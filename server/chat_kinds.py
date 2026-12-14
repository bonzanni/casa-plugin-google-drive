"""Casa's chat kinds, and the choice of how a file goes to the chat.

KINDS is a copy of Casa v0.397.1's MEDIA_POLICIES (media_policies.py): the
extensions, size caps and magic predicates, the predicates copied as code. It
is a copy, so a newer Casa that adds or changes a kind needs this updated; a
kind Casa refuses at run time is handled by as_zip.
"""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import PurePath
from typing import Callable, NamedTuple

_MB = 1024 * 1024


class Kind(NamedTuple):
    extensions: frozenset[str]          # lower-cased, dot-prefixed
    size_cap: int                       # bytes
    accepts: Callable[[bytes], bool]    # magic predicate over the whole content


def _accepts_pdf(head: bytes) -> bool:
    return head.startswith(b"%PDF-")


def _accepts_photo(head: bytes) -> bool:
    # JPEG SOI (FF D8 FF) or the 8-byte PNG signature.
    return head[:3] == b"\xff\xd8\xff" or head[:8] == b"\x89PNG\r\n\x1a\n"


def _accepts_mp3(head: bytes) -> bool:
    # ID3v2 tag, or a VALIDATED MPEG Layer-III frame header. The bare 11-bit
    # sync mask (FF Ex) is too broad — it also matches ADTS AAC (FF F1) and
    # MPEG Layer I/II, and would index past short input. Require, in order:
    if head[:3] == b"ID3":
        return True
    if len(head) < 4:
        return False
    if head[0] != 0xFF:
        return False
    b1, b2 = head[1], head[2]
    if (b1 & 0xE0) != 0xE0:        # 11-bit frame sync
        return False
    if (b1 & 0x18) == 0x08:        # MPEG version ID: reserved -> reject
        return False
    if (b1 & 0x06) != 0x02:        # Layer III only (rejects AAC's reserved 00 + Layer I/II)
        return False
    if (b2 & 0xF0) in (0x00, 0xF0):  # bitrate index: free/bad -> reject
        return False
    if (b2 & 0x0C) == 0x0C:        # sample-rate index: reserved -> reject
        return False
    return True


def _accepts_ogg_opus(head: bytes) -> bool:
    # Ogg container whose first page carries the Opus ID header (RFC 7845: the
    # OpusHead magic sits in the first packet, alone on the first Ogg page).
    return head[:4] == b"OggS" and b"OpusHead" in head[:64]


# ZIP fixed-size record headers (APPNOTE 4.3.7 / 4.3.16): a local file header
# is 30 bytes before its variable-length name, an end-of-central-directory
# record is 22 bytes before its variable-length comment. Requiring the floor
# turns a truncated 4-byte signature stub into a refusal instead of a delivered
# fragment — free, because the whole buffer is already resident. These are
# sanity floors, not structural validation: this table is a magic gate, never a
# parser (the full minima are 30 + name + extra, and 22 + comment).
_ZIP_LOCAL_HEADER_MIN = 30
_ZIP_EOCD_MIN = 22


def _accepts_zip(content: bytes) -> bool:
    # PK\x03\x04 = local file header (an archive with at least one member);
    # PK\x05\x06 = a bare EOCD, i.e. the legitimately empty archive.
    # DELIBERATELY refused, though a ZIP reader would open them: PK\x07\x08
    # (spanned — the delivered volume is incomplete without the others), an SFX
    # stub (starts `MZ`), a shebang-prefixed archive, and the ZIP64-form empty
    # archive (PK\x06\x06). This kind is conventional single-file archives; an
    # executable or script prefix is not that.
    if content.startswith(b"PK\x03\x04"):
        return len(content) >= _ZIP_LOCAL_HEADER_MIN
    if content.startswith(b"PK\x05\x06"):
        return len(content) >= _ZIP_EOCD_MIN
    return False


# Every Office Open XML package (.docx, .xlsx, .pptx) carries an item with
# this name, and a ZIP stores member names uncompressed, so the name appears in
# the bytes wherever the writer put the item in the archive.
_OOXML_CONTENT_TYPES = b"[Content_Types].xml"


def _accepts_office(content: bytes) -> bool:
    return (content.startswith(b"PK\x03\x04")
            and len(content) >= _ZIP_LOCAL_HEADER_MIN
            and _OOXML_CONTENT_TYPES in content)


# Control characters refused by the `text` kind: all of C0 except TAB (09),
# LF (0A) and CR (0D), plus DEL (7F) and the C1 block (80-9F). Compiled once —
# a per-character `unicodedata.category` loop over a 5 MB artifact is seconds
# of Python; this is one C-level scan. A BOM (U+FEFF) is Cf, not Cc, so it
# passes and is delivered verbatim: `capture` returns exactly what it read.
#
# This refuses ESC, so an ANSI-coloured diagnostic dump does not qualify and
# its producer must strip the colour. That is the narrow reading, taken
# deliberately and for an asymmetric reason: ADMITTING a control byte later is
# backward-compatible with every producer, while WITHDRAWING one breaks
# whatever had come to rely on it. Start strict; relax on a real producer.
_TEXT_FORBIDDEN_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def _accepts_text(content: bytes) -> bool:
    # #565: whole-buffer validation of ENCODING, never of STRUCTURE — see the
    # table entry. Empty is refused rather than delivered as a zero-byte
    # document. The strict decode also excludes lone surrogates, truncated
    # sequences and overlong forms. `UnicodeDecodeError` is the only
    # content-induced exception either call can raise: the codec name is a
    # fixed built-in (no `LookupError`), the pattern is a constant that
    # compiles at import (no `re.error`), and the subject is always `bytes`
    # from `_read_capped` (no `TypeError`).
    if not content:
        return False
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return _TEXT_FORBIDDEN_CONTROLS.search(text) is None


KINDS: dict[str, Kind] = {
    "document": Kind(frozenset({".pdf"}), 20 * _MB, _accepts_pdf),
    "photo": Kind(frozenset({".jpg", ".jpeg", ".png"}), 10 * _MB, _accepts_photo),
    "audio": Kind(frozenset({".mp3"}), 20 * _MB, _accepts_mp3),
    "voice": Kind(frozenset({".ogg", ".oga"}), 20 * _MB, _accepts_ogg_opus),
    "zip": Kind(frozenset({".zip"}), 20 * _MB, _accepts_zip),
    "text": Kind(frozenset({".txt", ".md", ".csv", ".log", ".json", ".yaml",
                            ".yml", ".sta", ".940"}), 5 * _MB, _accepts_text),
    "office": Kind(frozenset({".docx", ".xlsx", ".pptx"}), 20 * _MB,
                   _accepts_office),
}


@dataclass(frozen=True)
class Delivery:
    kind: str
    filename: str
    data: bytes
    zipped: bool
    reason: str


class TooLarge(ValueError):
    """The file does not fit the chat even inside a zip."""


def _zip_of(filename: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(filename, data)
    return buf.getvalue()


def _zipped(filename: str, data: bytes, reason: str) -> Delivery:
    packed = _zip_of(filename, data)
    cap = KINDS["zip"].size_cap
    if len(packed) > cap:
        raise TooLarge(f"{filename} is over the {cap // _MB} MB limit even inside a zip.")
    return Delivery("zip", f"{filename}.zip", packed, True, reason)


def choose(filename: str, data: bytes) -> Delivery:
    suffix = PurePath(filename).suffix.lower()
    over_cap = None
    rejected = False
    for name, kind in KINDS.items():
        if suffix not in kind.extensions:
            continue
        if len(data) > kind.size_cap:
            over_cap = over_cap or kind.size_cap
            continue
        if kind.accepts(data):
            return Delivery(name, filename, data, False, "")
        rejected = True
    if over_cap is not None:
        reason = (f"The file is over the {over_cap // _MB} MB limit for its kind, "
                  "so it is inside a zip.")
    elif rejected:
        reason = (f"Casa's chat does not accept this file's content as a {suffix} "
                  "file, so it is inside a zip.")
    elif not suffix:
        reason = ("Casa's chat has no kind for a file without an extension, "
                  "so it is inside a zip.")
    else:
        reason = f"Casa's chat has no kind for {suffix} files, so it is inside a zip."
    return _zipped(filename, data, reason)


def as_zip(d: Delivery) -> Delivery:
    """For when the running Casa refuses a kind this copy has."""
    return _zipped(d.filename, d.data,
                   "Casa's chat refused the file as it is, so it is inside a zip.")
