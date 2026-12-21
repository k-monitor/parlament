"""Reading the EVNYR site: the home page, the XML snapshot, a declaration page.

The site is a client-rendered app whose search sits behind a proof-of-work
challenge (ALTCHA), so it is not scraped. It does not need to be, because the
site publishes a **daily export of every public declaration** as its open-data
channel ("A fájlt szabadon feldolgozhatja, és az eredményeket nyilvánosan is
megoszthatja"). That file is regenerated under a date-stamped name, so its URL
is read off the home page's download button rather than built. The export
carries everything except the PDF, which only the declaration's own
(server-rendered) page links to.

**Which export.** Until late 2026 the export was a CSV. It is now offered as
XLSX and as XML, and the CSV is gone (its path 404s). The XLSX keeps the CSV's
layout, which zipped each declaration's independent lists side by side (row *i*
carried the *i*-th property, the *i*-th car and the *i*-th account at once, all
unrelated). The XML does not need that: it nests each list entry as its own
element, so it is the one read here.

**The XML's shape.** ``<nyilatkozatok>`` holds one ``<nyilatkozat>`` per
declaration. Its header fields (name, organisation, office, type, finalisation
time) are its direct children. Its contents sit under ``<values>``, as
**sections** (``<kovetelesek>``, the claims) that hold **lists** whose every
entry is one element of leaf fields (``<ertekpapirok><isin>…``), plus the odd
single value (``<egyebKozlendok>``, or a section's own
``<nyilatkozattetelHelye>``). Content keys are the element paths, dotted
(``kovetelesek.ertekpapirok``), which are the column names of the CSV and XLSX
too, so records read from either look the same.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET

logger = logging.getLogger(__name__)

HOST = "https://vagyonnyilatkozat-pub.parlament.hu"
HOME_URL = HOST + "/"

# The header fields (a declaration's direct children outside ``<values>``),
# mapped to the record's own keys. ``modositva`` is not in today's export, but
# the site's own search indexes it as a header field ("modified at"), so it is
# mapped in advance rather than left to land as content when it appears.
# ``vagyoniAllapotNapja`` (the day the declared assets are stated as of) came
# with the XML export.
HEADER_COLUMNS = {
    "nev": "name",
    "szervezet": "organisation",
    "tisztseg": "office",
    "nyilatkozatTipusa": "type",
    "veglegesites": "finalizedAt",
    "modositva": "modifiedAt",
    "schemaVersion": "schemaVersion",
    "vagyoniAllapotNapja": "assetsAsOf",
}

# The form's sections: elements that group lists, never one entry of a list.
# Named up front because a section whose lists are all empty looks exactly like
# a list with one entry (``<gazdasagiErdekeltseg>`` holding only its
# ``<nyilatkozattetelHelye>``, as most declarations' does), so its shape in one
# file cannot tell them apart. A section added upstream is still recognised
# from any declaration in the file that fills one of its lists.
SECTIONS = frozenset({
    "nagyErtekuIngosagok", "kovetelesek", "tartozasok", "jovedelemnyilatkozat",
    "gazdasagiErdekeltseg",
})

# The XML spells the type out ("Nyitó vagyonnyilatkozat"), where the CSV had
# it short ("Nyitó"). Every record is a vagyonnyilatkozat, so the short form is
# kept: it is what the registry and the API have always held, and what the
# profile's type labels are keyed on ("{type} vagyonnyilatkozat").
_TYPE_SUFFIX_RE = re.compile(r"\s+vagyonnyilatkozat$", re.IGNORECASE)

_XML_PATH_RE = re.compile(r"/media/napi/xml-snapshot/[A-Za-z0-9_.\-]+?\.xml")
_STAMP_RE = re.compile(r"_(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})\.\w+$")
# A declaration id is a UUID today. Anything id-shaped is accepted, so that a
# change of id scheme upstream degrades into links we can still build rather
# than an empty registry.
_ID_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z\-]{7,63}$")


def snapshot_url(home_html: str) -> str | None:
    """The newest XML snapshot the home page links to, absolute.

    The names differ only in their timestamp, so the lexically last is the
    newest."""
    paths = sorted(set(_XML_PATH_RE.findall(home_html or "")))
    return HOST + paths[-1] if paths else None


def snapshot_time(url: str | None) -> str | None:
    """The snapshot's own timestamp, from its file name, as ``YYYY-MM-DDTHH:MM``.

    It is the site's local (Budapest) time. The page prints the same moment
    ("Frissítve: 2026. október 1., 01:00")."""
    m = _STAMP_RE.search(url or "")
    return f"{m.group(1)}T{m.group(2)}:{m.group(3)}" if m else None


def declaration_url(declaration_id: str) -> str:
    """The declaration's public page. It is the record itself (every field,
    plus the PDF button) and resolves for as long as the declaration is public,
    so it is the link that is always safe to publish."""
    return f"{HOST}/nyilatkozat/{declaration_id}"


def pdf_url(page_html: str, declaration_id: str) -> str | None:
    """The PDF the declaration page links to, absolute, or ``None``.

    The file name carries a date and a slug of the name that the export has no
    field for (``vagyonnyilatkozat_20260929_dr.hoffman_istvan.pdf`` for a
    declaration finalised on 09-20), so it cannot be built and has to be read.
    The match is anchored on the declaration's own id, so a link to some other
    document on the page can never be taken for it."""
    pat = re.compile(r"/media/nyilatkozat/(?:[^\"'\\\s<>]+/)?"
                     + re.escape(declaration_id)
                     + r"/[^\"'\\\s<>/]+?\.pdf", re.IGNORECASE)
    m = pat.search(page_html or "")
    return HOST + m.group(0) if m else None


def _clean(value) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _tag(elem) -> str:
    """An element's name, without the namespace the export might one day add."""
    return elem.tag.rpartition("}")[2] if isinstance(elem.tag, str) else ""


def _put(d: dict, key: str, value: str) -> None:
    """Set ``d[key]``. A second, different value for the same key goes on a
    line of its own, never silently in place of the first."""
    old = d.get(key)
    if old is None:
        d[key] = value
    elif f"\n{value}\n" not in f"\n{old}\n":
        d[key] = f"{old}\n{value}"


def _root(data: bytes | str) -> ET.Element:
    raw = data.encode("utf-8") if isinstance(data, str) else (data or b"")
    # The export has no DTD. One that declares entities is the only way an XML
    # file can make the parser do more than read it, so a file with any is
    # refused rather than parsed.
    if re.search(rb"<!(?:DOCTYPE|ENTITY)", raw, re.IGNORECASE):
        raise ValueError("the XML snapshot has a DOCTYPE, which the export never has")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise ValueError(f"the XML snapshot does not parse: {e}") from e
    if _tag(root) != "nyilatkozatok":
        raise ValueError(f"the XML snapshot's root is <{_tag(root)}>, "
                         "not <nyilatkozatok>")
    return root


def _content_elements(decl: ET.Element):
    """The elements holding a declaration's contents: everything under
    ``<values>``, and any other non-header child, so that a field the export
    adds beside ``<values>`` lands as content rather than being dropped."""
    for child in decl:
        tag = _tag(child)
        if tag == "values":
            yield from child
        elif tag != "id" and tag not in HEADER_COLUMNS:
            yield child


def _sections(decls: list[ET.Element]) -> set[str]:
    """:data:`SECTIONS`, plus every path in the file that holds an element
    with children of its own. A list entry is flat, so such a path groups lists
    rather than being one."""
    found = set(SECTIONS)

    def walk(elems, prefix: str) -> None:
        for e in elems:
            path = f"{prefix}.{_tag(e)}" if prefix else _tag(e)
            if any(len(c) for c in e):
                found.add(path)
                walk(e, path)

    for d in decls:
        walk(_content_elements(d), "")
    return found


def _read(elems, prefix: str, sections: set[str], lists: dict,
          scalars: dict) -> None:
    for e in elems:
        path = f"{prefix}.{_tag(e)}" if prefix else _tag(e)
        if path in sections:
            _read(e, path, sections, lists, scalars)
        elif len(e):
            # One entry of the list at ``path``. Its fields are leaves: an
            # element below one would have made ``path`` a section.
            item: dict = {}
            for f in e:
                if (v := _clean(f.text)):
                    _put(item, _tag(f), v)
            if item:
                lists.setdefault(path, []).append(item)
        elif (v := _clean(e.text)):
            _put(scalars, path, v)


def parse_xml(data: bytes | str) -> list[dict]:
    """Every declaration in an XML snapshot, in file order.

    Each is ``{id, name, organisation, office, type, finalizedAt, modifiedAt,
    schemaVersion, assetsAsOf, content}``. ``content`` maps a dotted path in the
    declaration to either a **list of entries** (``"ingatlanok": [{"telepules":
    ..., ...}]``) or a **single text** (``"egyebKozlendok": "..."``). The paths
    are upstream's own names, so they match the field labels of the site's form
    one to one. Empty elements are dropped, an entry with no field filled is no
    entry, and a list with no entries is left out. Values are kept as written,
    whitespace aside: amounts are free text upstream ("Aktuális érték:
    211448,29 EUR (77083474 HUF)"), and reading numbers into them would be
    inventing a precision the declarant never gave.

    Raises ``ValueError`` on a file that does not parse or whose root is not
    ``<nyilatkozatok>``: that is not the export this was written against."""
    root = _root(data)
    decls = [e for e in root if _tag(e) == "nyilatkozat"]
    if len(decls) != len(root):
        logger.warning("The XML snapshot holds %d element(s) other than "
                       "<nyilatkozat>; they are ignored", len(root) - len(decls))
    sections = _sections(decls)

    out: list[dict] = []
    seen: set[str] = set()
    skipped = 0
    for decl in decls:
        header: dict = {}
        for child in decl:
            if (tag := _tag(child)) == "id" or tag in HEADER_COLUMNS:
                if (v := _clean(child.text)):
                    header.setdefault(tag, v)
        did = header.get("id")
        if not did or not _ID_RE.match(did):
            skipped += 1
            continue
        if did in seen:
            logger.warning("Declaration %s is in the XML snapshot twice; the "
                           "first is kept", did)
            continue
        seen.add(did)
        rec: dict = {"id": did}
        for tag, key in HEADER_COLUMNS.items():
            rec[key] = header.get(tag)
        if rec["type"]:
            rec["type"] = _TYPE_SUFFIX_RE.sub("", rec["type"]) or rec["type"]
        lists: dict = {}
        scalars: dict = {}
        _read(_content_elements(decl), "", sections, lists, scalars)
        for path in scalars.keys() & lists.keys():
            # A path filled both as a list and as a single text. The export has
            # never done this; the text is kept as one more entry of the list.
            logger.warning("Declaration %s fills %s both as a list and as a "
                           "text; the text is kept as one more entry", did, path)
            lists[path].append({"": scalars.pop(path)})
        rec["content"] = {**scalars, **lists}
        out.append(rec)
    if skipped:
        logger.warning("%d declaration(s) in the XML snapshot have no usable "
                       "id and are skipped", skipped)
    return out
