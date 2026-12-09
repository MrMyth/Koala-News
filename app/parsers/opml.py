"""Import and export OPML subscriptions without fetching any resources."""
from __future__ import annotations

from urllib.parse import urlsplit

from lxml import etree


MAX_OPML_BYTES = 5 * 1024 * 1024
MAX_OUTLINES = 10000
MAX_DEPTH = 32


class OpmlError(ValueError):
    pass


def _valid_url(value: str) -> bool:
    try:
        parts = urlsplit(value)
        return (parts.scheme in {"http", "https"} and bool(parts.hostname)
                and parts.username is None and parts.password is None
                and (parts.port is None or parts.port > 0)
                and not any(c.isspace() or ord(c) < 32 or ord(c) == 127
                            for c in value))
    except ValueError:
        return False


def _label(outline: etree._Element) -> str:
    return (outline.get("title", "").strip()
            or outline.get("text", "").strip())


def parse_opml(body: bytes) -> tuple[list[dict], int]:
    """Flatten nested folders while retaining the source order."""
    if not isinstance(body, bytes):
        raise OpmlError("OPML content must be bytes")
    if len(body) > MAX_OPML_BYTES:
        raise OpmlError("OPML content exceeds the byte limit")

    parser = etree.XMLParser(resolve_entities=False, load_dtd=False,
                             no_network=True, huge_tree=False)
    try:
        root = etree.fromstring(body, parser=parser)
    except (etree.XMLSyntaxError, ValueError) as exc:
        raise OpmlError("OPML content is not well-formed XML") from exc

    info = root.getroottree().docinfo
    if (info.doctype or info.internalDTD is not None
            or info.externalDTD is not None or info.system_url or info.public_id):
        raise OpmlError("DOCTYPE declarations are not allowed in OPML")
    if root.tag != "opml":
        raise OpmlError("The document root must be opml")
    outlines = root.find("body")
    if outlines is None:
        raise OpmlError("OPML must contain a body")

    sources: list[dict] = []
    skipped = 0
    count = 0
    # Iterator frames avoid recursion and avoid stacking every sibling at once.
    stack = [(iter(outlines), "", 1)]
    while stack:
        children, folders, depth = stack[-1]
        try:
            outline = next(children)
        except StopIteration:
            stack.pop()
            continue
        if outline.tag != "outline":
            continue
        count += 1
        if count > MAX_OUTLINES:
            raise OpmlError("OPML exceeds the outline count limit")
        if depth > MAX_DEPTH:
            raise OpmlError("OPML exceeds the outline depth limit")

        label = _label(outline)
        child_folders = folders
        if "xmlUrl" in outline.attrib:
            url = outline.get("xmlUrl", "").strip()
            feed_type = outline.get("type", "rss").strip().lower()
            if feed_type not in {"rss", "atom"} or not _valid_url(url):
                skipped += 1
            else:
                sources.append({"url": url, "name": label or url,
                                "folder": folders or None})
        elif label:
            child_folders = f"{folders} / {label}" if folders else label
        stack.append((iter(outline), child_folders, depth + 1))

    return sources, skipped


def build_opml(sources: list[dict]) -> bytes:
    """Keep flat folder names intact, including any slashes."""
    root = etree.Element("opml", version="2.0")
    head = etree.SubElement(root, "head")
    etree.SubElement(head, "title").text = "Koala News"
    body = etree.SubElement(root, "body")
    folders: dict[str, etree._Element] = {}
    for source in sources:
        folder = source.get("folder")
        parent = body
        if folder and folder.strip():
            if folder not in folders:
                folders[folder] = etree.SubElement(body, "outline",
                                                   title=folder, text=folder)
            parent = folders[folder]
        etree.SubElement(parent, "outline", type="rss", xmlUrl=source["url"],
                         title=source["name"], text=source["name"])
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True,
                          pretty_print=True)
