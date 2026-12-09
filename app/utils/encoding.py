"""Shared charset detection and decoding for feeds and articles."""
from __future__ import annotations

import codecs
import re
from email.message import Message

_META_CHARSET = re.compile(
    rb"<meta[^>]+?charset\s*=\s*[\"']?\s*([a-zA-Z0-9_.:-]+)", re.I)
_META_HTTP_CHARSET = re.compile(
    rb"<meta[^>]+?http-equiv\s*=\s*[\"']?content-type[\"']?"
    rb"[^>]+?content\s*=\s*[\"']?[^\"']*?charset\s*=\s*([a-zA-Z0-9_.:-]+)", re.I)
# UTF-8 bytes misdecoded as Latin-1/Windows-1252 produce these sequences.
_MOJIBAKE = re.compile(r"[\u00c0-\u00d1\u00c2][\u0080-\u00bf]")


def charset_from_content_type(content_type: str | None) -> str | None:
    """Return the charset declared in a Content-Type header, if any."""
    if not content_type:
        return None
    message = Message()
    message["content-type"] = content_type
    return message.get_content_charset()


def sniff_charset(body: bytes) -> str | None:
    """Find a charset declared in the first HTML/XML metadata block."""
    head = body[:8192]
    for pattern in (_META_CHARSET, _META_HTTP_CHARSET):
        match = pattern.search(head)
        if match:
            try:
                return match.group(1).decode("ascii")
            except UnicodeDecodeError:
                pass
    return None


def _penalty(text: str) -> int:
    return text.count("\ufffd") * 4 + len(_MOJIBAKE.findall(text))


def decode_body(body: bytes, content_type: str | None = None,
                declared: str | None = None, strict: bool = False) -> str:
    """Decode bytes using the least damaging of header, declaration and meta.

    A wrong server charset (for example ISO-8859-1 for UTF-8 text) decodes
    silently into mojibake, so candidates are scored instead of trusting the
    first one. In ``strict`` mode an unknown primary charset or bytes that are
    invalid for it raise, so callers can reject a broken document.
    """
    primary = charset_from_content_type(content_type) or declared or sniff_charset(body) or "utf-8"
    primary_name = codecs.lookup(primary).name  # unknown charset: raise in strict mode
    primary_text = None
    if strict:
        try:
            primary_text = body.decode(primary_name)
        except UnicodeDecodeError:
            # Some real-world legacy pages declare cp1251/windows-1251 but contain
            # a few bytes outside that codec. Keep Unicode codecs strict; allow a
            # tiny replacement budget only for non-Unicode codecs.
            if primary_name.startswith("utf"):
                raise
            primary_text = body.decode(primary_name, "replace")
            if primary_text.count("\ufffd") > 4:
                raise
    if primary_text is not None and _penalty(primary_text) == 0:
        return primary_text
    # Otherwise the declared charset is valid but clearly wrong: look for a
    # candidate that decodes the same bytes without mojibake or replacement.
    candidates: list[str] = []
    for encoding in (charset_from_content_type(content_type), declared,
                     sniff_charset(body), "utf-8"):
        if not encoding:
            continue
        try:
            name = codecs.lookup(encoding).name
            if strict:
                text = body.decode(name)  # invalid bytes for a candidate: skip it
                if _penalty(text) > 0:
                    continue
                candidates.append(name)
            else:
                candidates.append(name)
        except (LookupError, UnicodeDecodeError):
            continue
    best_text = "" if primary_text is None else primary_text
    best_penalty: int | None = None if primary_text is None else _penalty(primary_text)
    for encoding in dict.fromkeys(candidates):
        try:
            text = body.decode(encoding)
        except UnicodeDecodeError:
            text = body.decode(encoding, "replace")
        penalty = _penalty(text)
        if best_penalty is None or penalty < best_penalty:
            best_text, best_penalty = text, penalty
            if penalty == 0:
                break
    return best_text
