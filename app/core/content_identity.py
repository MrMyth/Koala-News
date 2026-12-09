from __future__ import annotations

import hashlib
from urllib.parse import parse_qsl, urlencode, urlsplit

_TRACKING_PARAMETERS = {
    "fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid",
    "igshid", "vero_id", "wickedid", "utm",
}


def content_hash(title: str, url: str) -> str:
    title_text = str(title or "").strip().casefold()
    try:
        parts = urlsplit(str(url or ""))
        query = urlencode(sorted(
            (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key.casefold() not in _TRACKING_PARAMETERS
            and not key.casefold().startswith("utm_")))
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        if ":" in host:
            host = f"[{host}]"
        userinfo = ""
        if parts.username is not None:
            userinfo = parts.username
            if parts.password is not None:
                userinfo += f":{parts.password}"
            userinfo += "@"
        netloc = userinfo + host
        if parts.port is not None:
            netloc += f":{parts.port}"
        location = (f"{scheme}://{netloc}{parts.path.rstrip('/')}"
                    + (f"?{query}" if query else "")) if scheme and netloc else ""
    except ValueError:
        location = ""
    if not title_text and not location:
        return ""
    basis = f"{title_text}|{location}"
    return hashlib.sha1(basis.encode("utf-8", "replace")).hexdigest()
