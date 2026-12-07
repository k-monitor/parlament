"""Read an amending bill (novella) and apply it to a law's text (BILL-14).

Hungarian amending provisions are written to a closed set of formulas fixed by
the drafting rules (61/2009. IRM rendelet), which is what makes them parseable:

* **replace** — ``Az Szkt. 26. § (4) bekezdése helyébe a következő rendelkezés
  lép: „(4) …”``
* **insert** — ``Az Szkt. 26. §-a a következő (4a) bekezdéssel egészül ki: „…”``
* **text replace** — ``Az Szkt. 14/D. § (5) bekezdésében az „X” szövegrész
  helyébe az „Y” szöveg lép`` (one occurrence; ``szövegrészek`` = all of them)
* **repeal** — ``Hatályát veszti az Szkt. 14/D. § (2) és (3) bekezdése``, or
  only a fragment: ``… 26. § (2) bekezdésében a „vagy a kancellár” szövegrész``

The law is named once with its abbreviation (``a szakképzésről szóló 2019. évi
LXXX. törvény (a továbbiakban: Szkt.)``) and by the abbreviation after that.
Several instructions share one sentence as an enumeration (``Az Szkt. a) …,
b) … lép.``). An italic ``(Az oktatói testület dönt)`` line before a quote only
says which sentence the quoted point continues; it is not part of the new text.

A reference names one provision or a list of them — across several §s
(``348. § (3) bekezdésében, 350. § (4) bekezdésében …``), as a range
(``(26)–(29) bekezdése``, read off the law so a (26a) inserted since is in it),
or as an enumeration whose items share what precedes them (``1. § (4) bekezdés
a) f) pontjában …, b) g) pontja``). In a repeal the grammatical case tells a
provision repealed whole ("bekezdése") from one a fragment is repealed in
("bekezdésében az „X” szövegrész").

The target of every instruction is an njt unit id (:mod:`.njt`), so applying a
bill is editing a list of units. Measured against njt's own post-amendment
states (:mod:`.evaluate`) on the 35 adopted bills of cycle 43 whose text read
is the one adopted: of 3,445 instructions, 87% applied exactly as njt has them,
7% known failures (listed), 0.3% wrong without saying so, 6% not judgeable.
"""

from __future__ import annotations

import difflib
import re

from . import njt

# Bumped whenever parsing/applying changes, so cached per-bill results are redone.
# 12: references listed across sections, enumerations with a shared lead,
#     whole/fragment repeals told apart by case, subtitle and chapter titles,
#     ranges read off the law, mistyped quote marks, wrapped bill headings,
#     one sentence's text edits made at once.
# 13: annex points, preamble paragraphs and sub-chapters as units; numbered
#     sub-points ("5.7.") and points under numbered ones; sub-points set
#     inside their parent's text; subtitles replaced or added with their §s;
#     a heading added alone; insert + replace in one sentence; repeals naming
#     a law per item (several whole laws at once); dash-blind fragments;
#     bill typos ("helyében", "27/C. (2)", "Hatályukat vesztik").
PARSER_VERSION = 13

_ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}


def roman(s: str) -> int:
    total = prev = 0
    for ch in reversed(s.upper()):
        v = _ROMAN[ch]
        total = total - v if v < prev else total + v
        prev = max(prev, v)
    return total


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ").replace("­", "")).strip()


# --- the bill's body ------------------------------------------------------------

_TITLE_LINE = re.compile(r"^\d{4}\. évi [.…]+ ?törvény")
_END_LINE = re.compile(r"^(Általános indokolás|Indokolás|INDOKOLÁS|Részletes indokolás|"
                       r"ÁLTALÁNOS INDOKOLÁS|RÉSZLETES INDOKOLÁS)$")
_OWN_SECTION_LINE = re.compile(r"^\d+(?:/[A-Z]{1,2})?\. §$")
# The bill's own annex ("1. melléklet a 2026. évi ….. törvényhez" — the act has
# no number yet); an annex of an amended law names a real one, in a quote.
_OWN_ANNEX = r"(\d+)\. (?:számú )?melléklet a \d{4}\. évi [.…]+ ?törvényhez"
_OWN_ANNEX_LINE = re.compile(rf"^{_OWN_ANNEX}$")


def body(lines: list[dict]) -> list[dict]:
    """The enacting text: from the ``2026. évi ….. törvény`` title line to the
    justification. A bill and its egységes javaslat both carry a cover letter
    before it; a document without such a line is not a bill text (``[]``)."""
    start = next((i for i, r in enumerate(lines) if _TITLE_LINE.match(r["text"])), None)
    if start is None:
        return []
    end = next((i for i, r in enumerate(lines) if i > start and _END_LINE.match(r["text"])),
               len(lines))
    return lines[start:end]


_HEADING_START = re.compile(r"^\d+\.\s+[A-ZÁÉÍÓÖŐÚÜŰ]")
# A quote mark typed wrong where a quote ends: „X„ szövegrész, „X" szöveg —
# inside a quote, an opening or straight mark right before the instruction's
# "szöveg(rész)" (or a line end) can only be the closing one.
_STRAY_CLOSE = re.compile(r"[,.;:]?\s*(?:szöveg|\n|$)")


def _quote_marks(text: str) -> str:
    """An opening „ typed as two commas (",,") — which prose never has."""
    return text.replace(",,", "„")


def _quote_step(text: str, i: int, depth: int, last: str = "") -> int:
    """The quote depth after ``text[i]`` (see :func:`tokenize`); ``last`` is the
    last non-space character before it — a straight quote right after "…
    lép:" opens the new text the bill quotes (some bills are typed so)."""
    ch = text[i]
    if ch == "„" and not (depth and _STRAY_CLOSE.match(text, i + 1)):
        return depth + 1
    if ch == '"' and not depth and last == ":":
        return 1
    if depth and (ch == "”" or (ch in "„\"“" and _STRAY_CLOSE.match(text, i + 1))):
        return depth - 1
    return depth


def _margin(lines: list[dict]) -> float:
    """The body's left margin: where most lines start."""
    xs: dict[int, int] = {}
    for r in lines:
        k = round(r.get("x", 0))
        xs[k] = xs.get(k, 0) + 1
    return float(max(xs, key=xs.get)) if xs else 0.0


def _heading_lines(lines: list[dict]) -> set[int]:
    """The bill's own subtitles ("2. A nemzetközi bűnügyi jogsegélyről szóló …
    törvény módosítása") right before one of its own ``N. §`` lines. A heading
    is centred, so a long one wraps over several lines each set in from the
    margin — but so wide that it can start near the margin too, which is why
    a numbered line or two right before the § is taken even at the margin.
    Neither reaches into a quote or across a line that ends a sentence."""
    out: set[int] = set()
    margin = _margin(lines)
    depth, start_depth, last = 0, [], ""
    for r in lines:
        start_depth.append(depth)
        t = _quote_marks(r["text"]) + "\n"
        for i in range(len(t)):
            depth = _quote_step(t, i, depth, last)
            last = t[i] if not t[i].isspace() else last
    for i, r in enumerate(lines):
        if not _OWN_SECTION_LINE.match(r["text"]) or start_depth[i]:
            continue
        for start in (i - 1, i - 2):
            if start < 0 or not _HEADING_START.match(lines[start]["text"]):
                continue
            span = range(start, i)
            if all(not lines[k]["text"].rstrip().endswith((":", ",")) for k in span):
                out.update(span)
                break
        # a longer one: the first line numbered and set in from the margin,
        # none inside a quote or ending a sentence or a list item
        for j in range(i - 1, max(i - 7, -1), -1):
            ln = lines[j]
            if start_depth[j] or "„" in ln["text"] \
                    or re.search(r"[.:;]$", ln["text"].rstrip()) \
                    or (j == i - 1 and ln["text"].rstrip().endswith(",")):
                break
            if _HEADING_START.match(ln["text"]) and ln.get("x", 0) > margin + 3:
                out.update(range(j, i))
                break
    return out


def tokenize(lines: list[dict]) -> list[tuple[str, str]]:
    """The body as alternating ``("out", text)`` / ``("q", text)`` segments.

    Quotes are „…”; nested ones are »…« in Hungarian, so a „ inside a quote is
    still counted, in case a source nests them anyway — unless it stands where
    the quote must end (a mistyped closing mark, :data:`_STRAY_CLOSE`), or one
    typo would swallow the rest of the bill. Centred lines outside a quote are
    the bill's own headings (``3. Záró rendelkezések``) and are dropped; the
    bill's own ``N. §`` and annex title lines are kept, or the annexes would
    read as part of the last section. A line ending in a real hyphen joins the
    next one without a space."""
    headings = _heading_lines(lines)
    segs: list[tuple[str, str]] = []
    cur: list[str] = []
    kind, depth, last = "out", 0, ""
    for li, r in enumerate(lines):
        t = _quote_marks(r["text"])
        if depth == 0 and (li in headings or (r.get("x", 0) > 110
                                              and not _OWN_SECTION_LINE.match(t)
                                              and not _OWN_ANNEX_LINE.match(t)
                                              and "„" not in t)):
            continue
        t += "" if re.search(r"[\w§)]-$", t) else "\n"
        for i, ch in enumerate(t):
            after = _quote_step(t, i, depth, last)
            last = ch if not ch.isspace() else last
            if depth == 0 and after:
                segs.append((kind, "".join(cur))); cur = []; kind = "q"
            elif depth and not after:
                segs.append((kind, "".join(cur))); cur = []; kind = "out"
            else:
                cur.append(ch)      # text, or the marks of a nested quote
            depth = after
    segs.append((kind, "".join(cur)))
    return [s for s in segs if s[1] or s[0] == "q"]


def template(segs: list[tuple[str, str]]) -> tuple[str, list[str]]:
    """OUT text with ``⟦n⟧`` placeholders for the quotes, plus the quotes."""
    out, quotes = [], []
    for kind, text in segs:
        if kind == "q":
            out.append(f"⟦{len(quotes)}⟧")
            quotes.append(text)
        else:
            out.append(text)
    return "".join(out), quotes


def restore(text: str, quotes: list[str], limit: int = 0) -> str:
    """Put the quotes back into a template fragment (for showing a reader the
    bill's own wording)."""
    def sub(m):
        q = norm(quotes[int(m.group(1))])
        if limit and len(q) > limit:
            q = q[:limit].rstrip() + " …"
        return f"„{q}”"
    return re.sub(r"⟦(\d+)⟧", sub, text)


_SEC_RE = re.compile(rf"(?m)^(?:(\d+(?:/[A-Z])?)\. §|{_OWN_ANNEX})\s*$")
# A paragraph of the bill — not a line that starts with a reference to some
# ("(1e) és (1f) bekezdéssel egészül ki").
_PAR_RE = re.compile(r"(?m)^\((\d+[a-z]?)\) "
                     r"(?!(?:(?:és|,|–|-)\s*\(\d+[a-z]?\)\s*)*bekezdés)")
# An annex's own points: "1. Az Ftv. 1. mellékletében foglalt táblázat …"
_ANNEX_POINT_RE = re.compile(r"(?m)^(\d+)\. (?=[A-ZÁÉÍÓÖŐÚÜŰ])")


def own_sections(tmpl: str) -> list[tuple[str, str]]:
    """The bill's own sections as ``("1. §", text)`` and its annexes as
    ``("1. melléklet", text)``; text before the first one (the title and
    preamble) as ``("", text)``."""
    marks = list(_SEC_RE.finditer(tmpl))
    out = [("", tmpl[:marks[0].start()] if marks else tmpl)]
    for i, m in enumerate(marks):
        key = f"{m.group(1)}. §" if m.group(1) else f"{m.group(2)}. melléklet"
        out.append((key, tmpl[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(tmpl)]))
    return out


def own_provisions(tmpl: str) -> list[tuple[str, str]]:
    """The bill's own paragraphs: ``("2. § (1)", text)`` — or the whole section
    where it has no numbered paragraphs. An annex amending a law does so in
    numbered points, one instruction each: ``("1. melléklet 2. pont", text)``."""
    out = []
    for sec, text in own_sections(tmpl)[1:]:
        if sec.endswith("melléklet"):
            pts = list(_ANNEX_POINT_RE.finditer(text))
            if not pts:
                out.append((sec, text.strip()))
            for j, p in enumerate(pts):
                out.append((f"{sec} {p.group(1)}. pont",
                            text[p.end(): pts[j + 1].start() if j + 1 < len(pts) else len(text)].strip()))
            continue
        pars = list(_PAR_RE.finditer(text))
        if not pars:
            out.append((sec, text.strip()))
            continue
        for j, p in enumerate(pars):
            out.append((f"{sec} ({p.group(1)})",
                        text[p.end(): pars[j + 1].start() if j + 1 < len(pars) else len(text)].strip()))
    return out


# --- references ---------------------------------------------------------------

_LIST = r"(?:\s*(?:,|és|–|-)\s*{0})*"
# a § number, with its book in a code divided into books ("6:105. §", the Ptk.)
_SZ_NUM = r"(?:\d+:)?\d+(?:/[A-Z]{1,2})?\.?"
# A point is a letter, or a Hungarian digraph past z ("zs)", "dzs)"), or a
# number ("23.", "1a.", "23/f.", "5.8." — a point numbered under another),
# or in an annex a part ("II. pont"); a sub-point is lettered ("aa)", "zsa)",
# or "a)" under a numbered point) or numbered ("3.", "5.7." — whose closing
# dot a bill now and then leaves off: "5.7. és 5.8 alponttal"). The first
# number of a range may go without its dot ("24–28. pont").
_PO_LAB = r"(?:[a-z]{1,3}\)|\d+(?:\.\d+)+\.?(?=\s)|\d+(?:/?[a-z]|/[A-Z])?\.|\d+(?:\.\d+)+[a-z]?\.|[IVXLCDM]+\.)"
_PO_FROM = r"(?:\d+(?:\.\d+)*(?:/?[a-z])?\.?\s*[–-]\s*)?"
_AP_LAB = r"(?:[a-z]{1,4}\)|\d+(?:\.\d+)+\.?|\d+/[A-Z]\.|\d+\.)"
_TOKEN_RE = re.compile(
    r"(?P<fe>[IVXLCDM]+(?:/[A-Z])?)\. [Ff]ejezet|"
    r"(?P<re>[A-ZÁÉÍÓÖŐÚÜŰ]{4,}) (?:Rész|RÉSZ)|"
    r"(?P<pb>\[\d+\])\s*preambulumbekezdés|"
    r"(?P<rr>[IVXLCDM]+)\. rész|"
    r"(?P<pr>preambulum)|"
    r"(?P<acq>⟦\d+⟧) (?:című )?alcím|"
    r"(?P<act>^[A-ZÁÉÍÓÖŐÚÜŰ][^⟦§()\d,;]{2,120}?) alcím|"
    r"(?P<alf>\d+[a-z]?)\. alfejezet|"
    rf"(?P<ac>{_SZ_NUM}{_LIST.format(_SZ_NUM)}) ?alcím|"
    r"(?P<mel>\d+(?:/[A-Z])?)\. (?:számú )?melléklet|(?P<mel0>(?<!\w)[Mm]elléklet)|"
    rf"(?P<sz>{_SZ_NUM}{_LIST.format(_SZ_NUM)}) ?§|"
    # a § whose sign the bill left out ("27/C. (2) bekezdés"): a number with a
    # letter is never a point or a list item's label
    r"(?P<szx>\d+/[A-Z])\.(?=\s*\(\d+[a-z]?\)\s*bekezdés)|"
    r"(?P<be>\(\d+[a-z]?\)(?:\s*(?:,|és|–|-)\s*\(\d+[a-z]?\))*)\s*bekezdés|"
    rf"(?P<ap>{_PO_FROM}{_AP_LAB}{_LIST.format(_AP_LAB)})\s*alpont|"
    rf"(?P<po>{_PO_FROM}{_PO_LAB}{_LIST.format(_PO_LAB)})\s*pont|"
    r"(?P<ny>nyitó szövegrész)|(?P<za>záró szövegrész)")
# How deep each kind of unit sits in an njt id. A §, a subtitle, a chapter, a
# part or an annex is addressed on its own (njt does not nest a § under its
# chapter); a sub-chapter ("2a. alfejezet", the Áfa tv.'s) is named within
# its chapter.
_LEVEL = {"fe": 0, "re": 0, "rr": 0, "pr": 0, "pb": 0, "ac": 0, "acq": 0, "act": 0, "mel": 0, "mel0": 0,
          "sz": 0, "szx": 0, "alf": 1, "be": 1, "po": 2, "ap": 3}
# What an annex reference takes in after it ("1. melléklet I. Fejezet 4. pontja",
# "melléklete preambulumának 2. pontja") is inside the annex, not the law's own.
_IN_ANNEX = {"fe", "re", "rr", "pr", "be", "po", "ap"}


def _is_range(spec: str) -> bool:
    return bool(re.search(r"–|-", spec)) and not re.search(r",|és", spec)


def _expand(spec: str, kind: str) -> list[str]:
    """``(2) és (3)`` → ``['2', '3']``; ``b)–d)`` → ``['b', 'c', 'd']``."""
    if kind == "be":
        items = re.findall(r"\((\d+[a-z]?)\)", spec)
    elif kind == "po":
        items = [x.replace("/", "") for x in
                 re.findall(r"([a-z]{1,3}(?=\)|\s*[–-])|[IVXLCDM]+(?=\.)|\d+(?:\.\d+)+[a-z]?(?=[.\s–-]|$)"
                            r"|\d+(?:/?[a-z]|/[A-Z])?(?=[\).]|\s*[–-]))",
                            spec)]
    else:
        items = [x.replace("/", "") for x in
                 re.findall(r"([a-z]{1,4}(?=\)|\s*[–-])|\d+/[A-Z](?=\.)|\d+(?:\.\d+)*(?=[\).]|\s*[–-]|\s|$))",
                            spec)]
    if len(items) == 2 and _is_range(spec):
        a, b = items
        da, db = re.fullmatch(r"(\d+(?:\.\d+)*)\.(\d+)", a), re.fullmatch(r"(\d+(?:\.\d+)*)\.(\d+)", b)
        if len(a) == len(b) == 1 and a.isalpha() and b.isalpha():
            items = [chr(c) for c in range(ord(a), ord(b) + 1)]
        elif a.isdigit() and b.isdigit():
            items = [str(i) for i in range(int(a), int(b) + 1)]
        elif da and db and da.group(1) == db.group(1):     # 5.1.–5.3.
            items = [f"{da.group(1)}.{i}" for i in range(int(da.group(2)), int(db.group(2)) + 1)]
        elif len(a) == len(b) == 2 and a[0] == b[0] and a.isalpha():
            items = [a[0] + chr(c) for c in range(ord(a[1]), ord(b[1]) + 1)]
        else:
            # (4a)–(4c), (4)–(4b): one number, a run of letters
            ma, mb = re.fullmatch(r"(\d+)([a-z]?)", a), re.fullmatch(r"(\d+)([a-z]?)", b)
            if ma and mb and ma.group(1) == mb.group(1) and mb.group(2) \
                    and (ma.group(2) or "a") <= mb.group(2):
                n = ma.group(1)
                items = [n] * (not ma.group(2)) + [
                    n + chr(c) for c in range(ord(ma.group(2) or "a"), ord(mb.group(2)) + 1)]
    return items


def _sections(spec: str) -> list[str]:
    """``18/C–18/E.`` → ``['18C', '18D', '18E']``; ``3. és 4.`` → ``['3', '4']``;
    ``6:105.`` → ``['6:105']``. A range across numbers with letters at an end
    (``17/A–19.``) cannot be enumerated without the law, so it keeps its ends
    and the plain numbers (and the applier reads the law between its ends)."""
    items = re.findall(r"(\d+:)?(\d+)(?:/([A-Z]{1,2}))?", spec)
    if len(items) == 2 and _is_range(spec):
        (ba, a, la), (bb, b, lb) = items
        book = ba or bb
        if a == b and lb:  # 18–18/B. § = 18, 18/A, 18/B
            first = ord(la) if la else ord("A")
            return [book + a] * (not la) + [book + a + chr(c) for c in range(first, ord(lb) + 1)]
        if int(a) < int(b):
            # "45–47/A." runs through 47 to 47/A
            mid = [book + str(n) for n in range(int(a) + 1, int(b) + (1 if lb else 0))]
            return [book + a + la] + mid + [book + b + lb]
    return [bk + n + let for bk, n, let in items]


def _token_ids(m: re.Match) -> list[str]:
    k = m.lastgroup
    if k == "fe":
        return [f"FE{m.group('fe').replace('/', '')}"]
    if k == "re":
        return [f"RE{m.group('re').upper()}"]
    if k == "pr":
        return ["PR"]
    if k == "pb":
        return [f"PB{m.group('pb')[1:-1]}"]
    if k == "rr":       # an annex's part (a law's own parts are named in words)
        return [f"RM{m.group('rr')}"]
    if k == "alf":
        return [f"ALF{m.group('alf').upper()}"]
    if k == "szx":
        return [f"SZ{m.group('szx').replace('/', '')}"]
    if k == "ac":
        return [f"AC{n}" for n in _sections(m.group("ac"))]
    if k == "acq":      # a subtitle named by its title: resolved once quotes are known
        return [f"ACQ{m.group('acq')[1:-1]}"]
    if k == "act":      # … or by its title unquoted, at the head of an item
        return [f"AC={norm(m.group('act'))}"]
    if k == "mel":
        return [f"MEL{m.group('mel').replace('/', '')}"]
    if k == "mel0":     # a law's only annex: "melléklete"
        return ["MEL"]
    if k == "sz":
        return [f"SZ{n}" for n in _sections(m.group("sz"))]
    prefix = {"be": "BE", "po": "PO", "ap": "AP"}[k]
    # an annex's part ("II. pont") is told from a lettered point ("i) pont")
    return [f"RM{x}" if k == "po" and re.fullmatch(r"[IVXLCDM]+", x) else f"{prefix}{x.upper()}"
            for x in _expand(m.group(k), k)]


_WORD_END = re.compile(r"[\w-]*")
_TITLE_WORD = re.compile(r"\s+(cím\w*)")
# A reference that only says where something is: "a 394. §-át követő alcím".
_LOCATOR = re.compile(r"\s*(?:követő|megelőző|előtti|utáni)(?!\w)")
_PLACED_HEADING = re.compile(r"\s*(követő|megelőző)\s+(alcím\w*)")
# What may stand between two references of one list.
_FILLER = re.compile(r"(?:[\s,;–-]+|(?:és|valamint|illetve|továbbá|a|az|helyébe|szöveg\w*|lép\w*)"
                     r"(?!\w)|⟦\d+⟧|[a-z]{1,2}\)|\d{1,3}\.)*")


def ref_groups(text: str) -> list[dict]:
    """A reference phrase → its references, grouped as they are written.

    One phrase can name several provisions — ``348. § (3) bekezdésében, 350. §
    (4) bekezdésében és 357. § (5) és (6) bekezdésében`` — and each new § (or a
    unit no deeper than the one before it: ``(2) bekezdés a) pontja és (3)
    bekezdése``) starts another reference, keeping what it shares with the one
    before (the §). A group is what one stretch of words names: ``{refs: [(id,
    part)], end, word, range, locator}`` where part is ``"ny"`` (the opening
    text), ``"za"`` (the closing text), ``"cim"`` (the title) or None (the
    whole unit); ``word`` is the word the group ends on ("bekezdésében",
    "pontja") — its case tells a provision repealed whole from one a fragment
    is repealed in; ``range`` says the refs are a range written by its ends
    ("(26)–(29) bekezdése", which takes in a (26a) the law has between them);
    ``locator`` marks a reference that only places another ("a 394. §-át
    követő alcím")."""
    groups: list[dict] = []
    cur: list[list[tuple[int, str]]] = []
    part, end, word, rng, start = None, 0, "", False, 0

    def flush():
        nonlocal cur, part, rng
        if cur:
            refs = [("@".join(x for _, x in p), part) for p in cur]
            groups.append({"refs": refs, "start": start, "end": end, "word": word,
                           "range": rng and len(cur) > 1,
                           "locator": bool(_LOCATOR.match(text, end))})
            # "a 42/B. §-t megelőző alcím címében": the subtitle placed by it
            mh = _PLACED_HEADING.match(text, end)
            if mh:
                e, w, prt = mh.end(), mh.group(2), None
                mt = _TITLE_WORD.match(text, e)
                if mt:
                    e, w, prt = mt.end(), mt.group(1), "cim"
                side = "<" if mh.group(1) == "megelőző" else ">"
                groups.append({"refs": [(f"AC{side}{r}", prt) for r, _ in refs], "start": end,
                               "end": e, "word": w, "range": False, "locator": False})
        cur, part, rng = [], None, False

    for m in _TOKEN_RE.finditer(text):
        k = m.lastgroup
        w = _WORD_END.match(text, m.end()).group(0)
        if k in ("ny", "za"):
            if cur:
                part, end, word = k, m.end() + len(w), "szövegrész" + w
            continue
        ids = _token_ids(m)
        lvl = _LEVEL[k]
        spans = len(ids) > 1 and _is_range(m.group(k))
        if (k == "po" and cur and cur[-1][-1][0] == 2
                and re.fullmatch(r"PO\d[\d.]*[A-Z]?", cur[-1][-1][1])
                and all(re.fullmatch(r"PO[A-Z]{1,3}", x) for x in ids)
                and re.fullmatch(r"\s*", text[end:m.start()])):
            # "19. pont a) pont ah) alpontja": a lettered point under a
            # numbered one (njt's betusAlPont), with sub-points of its own
            ids = ["AP" + x[2:] for x in ids]
            lvl = 2.5
        if cur and cur[-1][0][1].startswith("MEL") and k in _IN_ANNEX:
            cur = [p + [(len(p), x)] for p in cur for x in ids]
            rng = False
        elif (k not in ("fe", "alf") and len(cur) == 1 and cur[0][-1][1].startswith("FE")
                and re.fullmatch(r"\s*", text[end:m.start()])):
            cur = [[(lvl, x)] for x in ids]   # "XIII. Fejezet 47. alcíme": context only
            rng = spans
        elif cur and lvl > cur[-1][-1][0]:
            rng = spans and len(cur) == 1
            cur = [p + [(lvl, x)] for p in cur for x in ids]
        elif cur and lvl > 0 and _FILLER.fullmatch(text[end:m.start()]):
            # the next of a list: it keeps what it shares with the one before
            prefix = [s for s in cur[-1] if s[0] < lvl]
            flush()
            cur = [prefix + [(lvl, x)] for x in ids]
            rng, start = spans, m.start()
        else:
            # A new reference — or one cut off from the one before by words
            # that name something else ("… 61. pontja, és b) melléklete XXII.
            # fejezet 1. pontjának …"): left bare, so it resolves to nothing
            # rather than to a point of the wrong provision.
            flush()
            cur = [[(lvl, x)] for x in ids]
            rng, start = spans, m.start()
        end, word = m.end() + len(w), m.group(0).split()[-1] + w
        mc = _TITLE_WORD.match(text, end)
        if mc:      # "XIII. Fejezet címe", "40/H. alcím címében": only its title
            part, end, word = "cim", mc.end(), mc.group(1)
    flush()
    return groups


def parse_refs(text: str) -> list[tuple[str, str | None]]:
    """Every reference of a phrase, in order: ``[(njt unit id, part), …]``."""
    return [r for g in ref_groups(text) if not g["locator"] for r in g["refs"]]


def parse_ref(text: str) -> tuple[list[str], str | None]:
    """A reference phrase → (njt unit ids, part) — the part of the first one
    (see :func:`ref_groups`)."""
    refs = parse_refs(text)
    return [r for r, _ in refs], (refs[0][1] if refs else None)


def _with_groups(groups: list[dict]) -> dict:
    """An instruction's targets: ``refs``, each one's ``parts`` when they are
    not all the same, and the ``ranges`` (first, last index into ``refs``)
    written by their ends."""
    refs: list[tuple[str, str | None]] = []
    ranges: list[list[int]] = []
    for g in groups:
        if g["locator"]:
            continue
        if g["range"]:
            ranges.append([len(refs), len(refs) + len(g["refs"]) - 1])
        refs += g["refs"]
    out = {"refs": [r for r, _ in refs], "part": refs[0][1] if refs else None}
    if len({p for _, p in refs}) > 1:
        out["parts"] = [p for _, p in refs]
    if ranges:
        out["ranges"] = ranges
    return out


def _part_of(ins: dict, k: int) -> str | None:
    return ins["parts"][k] if ins.get("parts") else ins.get("part")


def ref_label(jh: str) -> str | None:
    """The label a unit is introduced with in a quoted block: ``BE14`` → ``(14)``."""
    last = jh.split("@")[-1]
    m = re.match(r"^(SZ|BE|PO|AP|PB|MP|RE)((?:\d+:)?\d*(?:\.\d+)*)([A-Z]*)$", last)
    if not m:
        return None
    kind, num, let = m.groups()
    if kind == "SZ":
        return f"{num}{'/' + let if let else ''}. §"
    if kind == "BE":
        return f"({num}{let.lower()})"
    if kind == "PB":
        return f"[{num}]"
    if kind == "RE":
        return f"{let}." if let and not num else None
    return f"{num}{let.lower()}." if num else f"{let.lower()})"


def _split_raw(text: str, jhs: list[str]) -> list[str]:
    """Split a quoted block into one chunk per target, at each target's label —
    a label at the start of a line, not one quoted in running text (``a (4a),
    (4b) és (4d) bekezdés``). A target in another § than the one before it
    starts at that §'s number ("27. § (1) …"). Chunks keep their line breaks."""
    if len(jhs) < 2:
        return [text]
    cuts, pos, prev = [0], 0, jhs[0]
    for jh in jhs[1:]:
        sec = jh.split("@")[0]
        lab = ref_label(sec if "@" in jh and sec != prev.split("@")[0] else jh)
        m = re.compile(r"(?m)^\s*" + re.escape(lab) + r"\s").search(text, pos + 1) if lab else None
        if not m:
            return [text] + [""] * (len(jhs) - 1)
        cuts.append(m.start())
        pos, prev = m.start(), jh
    cuts.append(len(text))
    return [text[cuts[k]:cuts[k + 1]] for k in range(len(jhs))]


def split_units(text: str, jhs: list[str]) -> list[str]:
    """:func:`_split_raw`, each chunk as one line."""
    return [norm(c) for c in _split_raw(text, jhs)]


# --- instructions --------------------------------------------------------------

_ABBR_RE = re.compile(r"(\d{4})\. évi ([IVXLCDM]+)\. törvény\w*\s*\(a továbbiakban: ([^)]+?)\)")
_CIT_RE = re.compile(r"(\d{4})\. évi ([IVXLCDM]+)\. törvény")
_AMEND_HINT = re.compile(r"helyébe|egészül ki|[Hh]atályát veszti|szövegrész|[Nn]em lép hatályba")
# An enumeration item's label, before what an item can start with: a reference
# ("a) 20. § …", "1. 23. § …", "b) (2) bekezdésében", "f) ÖTÖDIK Rész címében"),
# a point of the provision the list hangs off ("… 1. § (4) bekezdés a) f)
# pontjában …, b) g) pontja") or a quote ("c) az „X” szövegrész helyébe …").
_ITEM_RE = re.compile(r"(?<![^\s,])(?:([a-z]{1,2})\)|(\d{1,3})\.) "
                      r"(?=\d|[IVXLCDM]+\. |(?:az? )?⟦|\(\d|[a-z]{1,3}\) |[A-ZÁÉÍÓÖŐÚÜŰ]{3,}\b"
                      r"|[A-ZÁÉÍÓÖŐÚÜŰ][^,;⟦§\d]{0,120}? alcím"
                      # … or the article before one of those, or before a law
                      # ("a) a 19. § …", "b) a Cstv. …", "a) az … szóló … törvény")
                      r"|az? (?:\d|[A-ZÁÉÍÓÖŐÚÜŰ]|[^;⟦§]{0,400}?\bszóló\b))")
# A law named inside another act's title is not the one amended: "a … szóló
# 2011. évi CLXX. törvény módosításáról szóló 2013. évi CXVIII. törvény
# 10/A. §-a" is about the 2013 act. The title runs on from the inner mention
# without an article up to the outer act's "szóló YYYY. évi N. törvény"; the
# next law of an enumeration ("… törvény és a … szóló …") starts with one, and
# a reference (§, a quote, a list item) is past the title.
_OUTER_RE = re.compile(r"(?=\s)(?!\s*(?:(?:és|valamint|illetve|továbbá)\s+)?az?\s)"
                       r"[^§⟦()]{0,250}?\sszóló (\d{4})\. évi ([IVXLCDM]+)\. törvény\w*")
_TAIL_RE = re.compile(r"\w*\s*\(a továbbiakban: [^)]+\)")


def abbreviations(tmpl: str) -> dict[str, str]:
    """``Szkt.`` → ``2019-80-00-00`` for every law the bill names with one."""
    out = {}
    for m in _ABBR_RE.finditer(norm(tmpl)):
        out[m.group(3).strip()] = njt.doc_id(m.group(1), roman(m.group(2)))
    return out


def _law_of(text: str, abbr: dict[str, str]) -> tuple[str | None, int | None]:
    """The amended law named first in an instruction, and where its mention
    ends — the outermost act when the first one named is inside its title."""
    best = None
    for ab, doc in abbr.items():
        m = re.search(r"(?<![\w.])" + re.escape(ab) + r"(?!\w)", text)
        if m and (best is None or m.start() < best[1]):
            best = (doc, m.start(), m.end())
    m = _CIT_RE.search(text)
    if m and (best is None or m.start() < best[1]):
        end = m.end()
        tail = _TAIL_RE.match(text, end)
        best = (njt.doc_id(m.group(1), roman(m.group(2))), m.start(), tail.end() if tail else end)
    if not best:
        return None, None
    doc, end = best[0], best[2]
    while m := _OUTER_RE.match(text, end):
        doc = njt.doc_id(m.group(1), roman(m.group(2)))
        tail = _TAIL_RE.match(text, m.end())
        end = tail.end() if tail else m.end()
    return doc, end


# A new § in a quoted block: its number at a line start, then its first
# paragraph, its title or its text — not a reference that a wrapped line happens
# to start with ("79. § (2) bekezdése szerint", "79. §-a", "79. § rendelkezéseit").
_NEW_SECTION = re.compile(r"(?m)^\s*((?:\d+:)?\d+(?:/[A-Z]{1,2})?)\. §"
                          r"(?=[ \t]*(?:$|\(1\)|\[|[A-ZÁÉÍÓÖŐÚÜŰ]))")


def _new_heading(new: str, what: str) -> list[list]:
    """The heading a new subtitle or chapter opens with, as units
    (``[jh, cls, label, text]``): "22/A. A még elégséges szolgáltatás …",
    "XLV/A. Fejezet KÜLFÖLDI ELEM ESETÉN …"."""
    head = _NEW_SECTION.split(new, 1)[0]
    lines = [ln.strip() for ln in head.split("\n") if ln.strip()]
    if not lines:
        return []
    m = re.match(r"^([IVXLCDM]+(?:/[A-Z])?)\. Fejezet\s*(.*)$", lines[0])
    if m and re.search(r"fejezet(?:t|ekk)", what, re.I):
        fe = "FE" + m.group(1).replace("/", "")
        # the chapter's title is in capitals; a subtitle of its own may follow
        title = [m.group(2)] + [ln for ln in lines[1:] if ln == ln.upper()]
        return [[fe, "fejezet", "", f"{m.group(1)}. Fejezet"],
                [f"{fe}@CIM", "fejezetCim", "", norm(" ".join(title))]]
    if re.search(r"alcím(?:m|ekk)", what, re.I):
        first = _NEW_SECTION.search(new)
        return _heading_units(lines, first.group(1) if first else "")
    return []


def _heading_units(lines: list[str], before: str) -> list[list]:
    """A subtitle's lines as a heading unit: numbered ("22/A. Az …") as njt's
    ``alcim``, unnumbered ("Átmeneti szabályok") as its ``tagoloCim`` — whose
    id njt makes up, so it is named here after the § it stands before."""
    m = re.match(r"^(\d+(?:/[A-Z])?)\.\s+(.+)$", lines[0])
    if m:
        return [["AC" + m.group(1).replace("/", ""), "alcim", f"{m.group(1)}.",
                 norm(" ".join([m.group(2)] + lines[1:]))]]
    return [[f"TA~{before.replace('/', '')}", "tagoloCim", "", norm(" ".join(lines))]]


def _section_heading(chunk: str) -> tuple[str, list[str]]:
    """A new § as quoted, and the heading lines that close it — the subtitle of
    the § after it ("… révén.\n155/B. Különös szabályok"): lines after its last
    sentence that end none."""
    lines = chunk.rstrip("\n").split("\n")
    k = len(lines)
    while k > 1 and lines[k - 1].strip() and not re.search(r"[.:;,!?”)\]]$", lines[k - 1].strip()):
        k -= 1
    if k == len(lines) or not re.search(r"[.:;!?”]$", lines[k - 1].strip()):
        return chunk, []
    return "\n".join(lines[:k]), [ln.strip() for ln in lines[k:] if ln.strip()]


_KIND_LEVEL = {"SZ": 0, "BE": 1, "PO": 2, "AP": 3}


def _parent_for(ref: str, new: str) -> str:
    """Where a unit new to the law goes when the bill names it beside another
    ("… f) pontja helyébe … lép, és e bekezdés a következő g) ponttal egészül
    ki"): under the part of ``ref`` above the new unit's kind."""
    lvl = _KIND_LEVEL.get(new[:2], 0)
    return "@".join(p for p in ref.split("@") if _KIND_LEVEL.get(p[:2], -1) < lvl)


def _next_label(lab: str) -> set[str]:
    if lab.isdigit():
        return {str(int(lab) + 1)}
    if lab == "z":
        return {"zs", "za"}
    return {lab[:-1] + chr(ord(lab[-1]) + 1)}


def _items(text: str) -> list[tuple[str | None, str, str]]:
    """An enumerated tail ``a) X, b) Y`` → ``[('a', lead, 'X'), ('b', lead, 'Y')]``.

    ``lead`` is what comes before the first item — the provision the items
    point into when they name only its points (``1. § (4) bekezdés a) f)
    pontjában …, b) g) pontja``). Only a run of labels counted from ``a)`` or
    ``1.`` is an enumeration, so a label that merely looks like one is not
    taken for an item."""
    picked, want = [], {"a", "1"}
    for m in _ITEM_RE.finditer(text):
        lab = m.group(1) or m.group(2)
        if lab in want:
            picked.append(m)
            want = _next_label(lab)
    if len(picked) < 2:
        return [(None, "", text)]
    lead = text[:picked[0].start()].strip()
    return [(m.group(1) or m.group(2), lead,
             text[m.end(): picked[i + 1].start() if i + 1 < len(picked) else len(text)])
            for i, m in enumerate(picked)]


# A fragment named by its words: "az „X” szövegrész", "az „X” és az „Y” szövegrész".
# (The article is now and then left out: "… alpontjában „X” szövegrész".)
_FRAG_RE = re.compile(r"(?:(?:az?|a) )?⟦\d+⟧(?:(?:,\s*|\s+(?:és|valamint|illetve)\s+)(?:(?:az?|a) )?⟦\d+⟧)*"
                      r"\s+szövegrész\w*")
_INESSIVE = re.compile(r"(?:ban|ben)$")
# A table and its parts: "táblázat", "C:23 mezője", "14. sora", "B oszlopa".
_TABLE = re.compile(r"táblázat|\bmező\w*|\d\.?\s+sor(?:a|ában|ába|ával|ral|át|ok|okkal|ai|aiban)?\b"
                    r"|\boszlop\w*")


def _refpart(text: str) -> str:
    """The part of an instruction that names what it amends: up to its first
    quote or the verb, not the law's own words quoted as context."""
    return re.split(r"⟦|\bhelyébe\b|\ba következő\b|\[", text, maxsplit=1)[0]


def parse_instruction(tmpl: str, quotes: list[str], abbr: dict[str, str],
                      at: str) -> list[dict]:
    """One paragraph of the bill → its instructions (``op`` + targets + text).

    ``op`` is one of ``replace``, ``insert``, ``replace_text``, ``delete_text``,
    ``insert_text``, ``append_sentence``, ``repeal``, ``repeal_law``; a
    paragraph that amends something we cannot read is ``unparsed`` (with a
    ``why``), and one that amends nothing is ``none``."""
    out = _instructions(tmpl, quotes, abbr, at)
    for ins in out:
        # a subtitle named by its title ("a „Záró rendelkezések” alcím
        # címében") is found by that title in the law
        titled = lambda r: f"AC={norm(quotes[int(r[3:])])}" if r.startswith("ACQ") else r  # noqa: E731
        if ins.get("refs"):
            ins["refs"] = [titled(r) for r in ins["refs"]]
        if ins.get("parent"):
            ins["parent"] = titled(ins["parent"])
    return out


_REPEAL_AT = re.compile(r"^Hatály(?:át|ukat) veszt?ik?\b\s*")
_REPEAL_END = re.compile(r"\s*hatály(?:át|ukat) veszt?ik?\.?$")
# What may follow an amended unit's name to say a new one replaces it: the
# bill's own word for the unit ("a következő alcím lép", "… preambulumbekezdés
# lép"); "helyében" is a typo bills make.
_REPLACE_RE = re.compile(
    r"^(?P<ref>.+?) helyébe(?:n)? a következő (?P<noun>rendelkezések|rendelkezés|szöveg|alcímek|alcím"
    r"|preambulumbekezdések|preambulumbekezdés|alfejezetcím|fejezetcím|fejezet|cím"
    r"|bekezdések|bekezdés|pontok|pont|alpontok|alpont)"
    r"\s+(?:lép|lépnek)\s*:?\s*(?P<tail>.*)$")


def _relative_refs(text: str, parent: str) -> dict:
    """References written relative to a unit named just before ("… 27/B. §-a
    … egészül ki, és a § (9)–(10) bekezdése helyébe …"): ``a §`` / ``e
    bekezdés`` is that unit, so what follows hangs under it."""
    text = re.sub(r"^(?:az?|e|ezen)\s+(?:§|bekezdés|pont)\w*\s*", "", text.strip())
    tg = _with_groups(ref_groups(text))
    if tg["refs"] and not tg["refs"][0].startswith("SZ"):
        tg["refs"] = [f"{_parent_for(parent, r)}@{r}" if _parent_for(parent, r) else r
                      for r in tg["refs"]]
    return tg


def _instructions(tmpl: str, quotes: list[str], abbr: dict[str, str],
                  at: str) -> list[dict]:
    t = norm(tmpl)
    # A repeal after sentences that amend nothing (a treaty's entry into force,
    # who carries the act out) — the bill glued into one provision.
    mrep = re.search(r"(?<=[.;] )Hatály(?:át|ukat) veszt?ik?\b", t)
    if mrep and not _AMEND_HINT.search(t[:mrep.start()]):
        t = t[mrep.start():]
    base = {"at": at, "src": t}
    # "E törvény …" / "Ez a törvény …" is the bill speaking of itself (entry
    # into force, cardinality, EU conformity) — never an amendment of a law.
    if not _AMEND_HINT.search(t) or re.match(r"^(?:E|Ez a) törvény\b", t):
        return [{**base, "op": "none"}]
    doc, lend = _law_of(t, abbr)
    if not doc:
        why = "rendelet" if re.search(r"rendelet\b|határozat\b", t) else "nincs törvény"
        return [{**base, "op": "unparsed", "why": why}]
    rest = t[lend:].strip()
    q = lambda n: quotes[int(n)]  # noqa: E731 — raw, newlines kept for splitting
    out: list[dict] = []

    law_mention = t[:lend].strip()

    def at_item(label):
        if not label:
            return at
        return f"{at} {label}." if label.isdigit() else f"{at} {label})"

    def quote_of(label, item, lead=""):
        """What to quote of an enumerated instruction: its own item, with the
        law named (and what the items hang off) — not the whole enumeration
        again for every item."""
        if not label:
            return t
        head = f"{law_mention} {lead}".strip()
        return f"{head} {label}{'.' if label.isdigit() else ')'} {item.strip()}"

    # "Nem lép hatályba a … 2025. évi CXI. törvény 14. § a) pontja": a provision
    # not yet in force — nearly always of an amending act — is called off. What
    # that leaves out is in the law the provision would have amended, which the
    # bill does not name, so it is shown rather than applied.
    if re.match(r"^Nem lép hatályba", t) or re.search(r"nem lép hatályba\.?$", rest):
        return [{**base, "op": "unparsed", "why": "hatálybalépés elmarad", "doc": doc}]

    # repeal (whole units, or a fragment of one). A reference in the
    # nominative ("… (2) bekezdése", "… §-a") is repealed whole; one in the
    # inessive ("… (2) bekezdésében", "… pontjában") is where a fragment named
    # after it is repealed — one list mixes both.
    if _REPEAL_AT.match(t) or _REPEAL_END.search(t):
        # Each item of an enumeration may name its own law ("Hatályukat
        # vesztik a) a Cstv. …, b) a Cstv. …"; "a) a … szóló 2025. évi XIII.
        # törvény, b) …" repeals several whole laws) or the one named before
        # the list.
        verb_at, verb_end = _REPEAL_AT.match(t), _REPEAL_END.search(t)
        whole = t[verb_at.end() if verb_at else 0: verb_end.start() if verb_end else len(t)].strip()
        for label, lead, it in _items(whole):
            ldoc, lend_ = _law_of(lead, abbr) if lead else (None, None)
            idoc, iend = _law_of(it, abbr)
            # the item's own law: named before any reference of the item
            own = bool(idoc) and not ref_groups(it[:iend])
            item_doc = idoc if own else (ldoc or doc)
            ctx_lead = lead[lend_:].strip() if ldoc else lead
            ctx_it = it[iend:] if own else it
            ctx = f"{ctx_lead} {ctx_it}".strip() if ctx_lead else ctx_it.strip()
            src = t if not label else norm(" ".join(
                [verb_at.group(0) if verb_at else "", lead,
                 f"{label}{'.' if label.isdigit() else ')'}", re.sub(r"\.\s*$", "", it),
                 verb_end.group(0) if verb_end else ""]))
            item = {**base, "at": at_item(label), "src": src, "doc": item_doc}
            ctx = re.sub(r"\.$", "", ctx.strip())
            if _TABLE.search(_refpart(ctx)):
                out.append({**item, "op": "unparsed",
                            "why": "melléklet (táblázat)" if "mellékle" in ctx else "táblázat"})
                continue
            if re.fullmatch(r"[\s,.;]*(?:(?:és|valamint|továbbá)[\s,.;]*)?", ctx):
                out.append({**item, "op": "repeal_law"})      # the law itself
                continue
            frags = list(_FRAG_RE.finditer(ctx))
            found: list[tuple[int, dict]] = []
            pending: dict[int, list] = {}
            groups = [g for g in ref_groups(ctx) if not g["locator"]]
            for gi, g in enumerate(groups):
                if _INESSIVE.search(g["word"]):
                    # every fragment named after it, up to the next provision
                    # ("… pontjában az „X” szövegrész és az „Y” szövegrész")
                    until = groups[gi + 1]["start"] if gi + 1 < len(groups) else len(ctx)
                    mine = [k for k, f in enumerate(frags) if g["end"] <= f.start() < until]
                    if not mine:
                        # a provision listed before the fragments it shares
                        # with the next one ("(3) és (4) bekezdésében az „X” …")
                        nxt = next((k for k, f in enumerate(frags) if f.start() >= g["end"]), None)
                        mine = [nxt] if nxt is not None else []
                    for k in mine:
                        pending.setdefault(k, []).append(g)
                    if not mine:    # a fragment we cannot read: shown, not dropped
                        found.append((g["end"], {**item, "op": "unparsed",
                                                 "why": "ismeretlen szerkezet"}))
                    continue
                found.append((g["end"], {**item, "op": "repeal", **_with_groups([g])}))
            for fi, groups in pending.items():
                every = bool(re.search(r"szövegrész(?:ek|ei)$", frags[fi].group(0)))
                for qn in re.findall(r"⟦(\d+)⟧", frags[fi].group(0)):
                    found.append((frags[fi].start(), {**item, "op": "delete_text",
                                                      **_with_groups(groups),
                                                      "old": norm(q(qn)), "all": every}))
            out += [e for _, e in sorted(found, key=lambda x: x[0])]
        return out or [{**base, "op": "unparsed", "why": "hatályon kívül helyezés", "doc": doc}]

    if re.search(r"melléklete? helyébe az? \d+\. melléklet lép", rest) \
            or re.search(r"melléklettel egészül ki", rest):
        return [{**base, "op": "unparsed", "why": "melléklet", "doc": doc}]

    # A table (an annex's, now and then a §'s) is a table on njt, not units:
    # its rows and cells ("táblázat C:23 mezője", "… 14. sorral") are not
    # read, and an edit of a cell must not land on the first like text
    # elsewhere in the annex.
    if len(_items(rest)) < 2 and _TABLE.search(_refpart(rest)):
        return [{**base, "op": "unparsed", "doc": doc,
                 "why": "melléklet (táblázat)" if "mellékle" in rest else "táblázat"}]

    # new unit(s) and a replacement in one sentence: "A Cstv. 27/B. §-a a
    # következő (8a) bekezdéssel egészül ki, és a § (9)–(10) bekezdése helyébe
    # a következő rendelkezések lépnek: „(8a) … (9) … (10) …”"
    m = re.match(r"^(?P<ref>[^⟦]+?)\s*a következő (?P<what>[^⟦]+?)\s+egészül ki,?\s+"
                 r"(?:és|valamint)\s+(?P<ref2>[^⟦]+?) helyébe(?:n)? a következő "
                 r"(?:rendelkezések|rendelkezés|szöveg)\s+(?:lép|lépnek)\s*:?\s*(?P<tail>.*)$", rest)
    if m:
        parent, _ = parse_ref(m.group("ref"))
        newrefs, _ = parse_ref(m.group("what"))
        qs = re.findall(r"⟦(\d+)⟧", m.group("tail"))
        if len(parent) == 1 and newrefs and qs:
            tg = _relative_refs(m.group("ref2"), parent[0])
            full = [nr if nr.startswith("SZ") else f"{parent[0]}@{nr}" for nr in newrefs]
            chunks = _split_raw("\n".join(q(n) for n in qs), full + tg["refs"])
            if tg["refs"] and all(c.strip() for c in chunks):
                n = len(full)
                return [{**base, "op": "insert", "doc": doc, "parent": parent[0],
                         "newrefs": newrefs, "new": "\n".join(chunks[:n])},
                        {**base, "op": "replace", "doc": doc, **tg, "new": "\n".join(chunks[n:])}]

    # replace whole provision(s)
    m = _REPLACE_RE.match(rest)
    if m:
        tg = _with_groups(ref_groups(m.group("ref")))
        qs = re.findall(r"⟦(\d+)⟧", m.group("tail"))
        if tg["refs"] and qs and len(tg["refs"]) == 1 and not tg["part"] \
                and tg["refs"][0].startswith(("AC", "TA", "FE")) \
                and _NEW_SECTION.search(q(qs[0])):
            # a subtitle replaced whole, with the §s it heads
            new = "\n".join(q(n) for n in qs)
            first = _NEW_SECTION.search(new)
            head = [ln.strip() for ln in new[:first.start()].split("\n") if ln.strip()]
            title = norm(" ".join(head))
            mt = re.match(r"^(?:[IVXLCDM]+(?:/[A-Z])?\. Fejezet|\d+(?:/[A-Z])?\.)\s+(.+)$", title)
            body_new = new[first.start():]
            secs = list(dict.fromkeys(f"SZ{n.replace('/', '')}" for n in _NEW_SECTION.findall(body_new)))
            return [{**base, "op": "replace_block", "doc": doc, **tg, "title": mt.group(1) if mt else title,
                     "newrefs": secs, "new": body_new}]
        if tg["refs"] and qs and any(re.fullmatch(r"MEL[0-9A-Z]*", r) for r in tg["refs"]) \
                and not tg["part"] and not re.match(r"\s*(?:\d+(?:/[A-Z])?\.\s*(?:számú\s+)?)?[Mm]elléklet",
                                                    q(qs[0])):
            # a whole annex replaced by quoted text that is not an annex: the
            # point it means was not read ("9. melléklet 2.2 pontja")
            return [{**base, "op": "unparsed", "why": "melléklet", "doc": doc}]
        if tg["refs"] and qs:
            new = "\n".join(q(n) for n in qs)
            # "… f) pontja helyébe a következő rendelkezés lép, és e bekezdés a
            # következő g) ponttal egészül ki: „f) …” „g) …”" — both at once
            both = re.match(r"^,?\s*(?:és|valamint)\s+(?:[ae]z?\s+(?:§|bekezdés|pont)\w*\s+)?"
                            r"a következő (?P<what>.+?)\s+egészül ki", m.group("tail"))
            newrefs = [r for r, _ in parse_refs(both.group("what"))] if both else []
            if newrefs:
                parent = _parent_for(tg["refs"][-1], newrefs[0])
                full = [nr if nr.startswith("SZ") or not parent else f"{parent}@{nr}"
                        for nr in newrefs]
                chunks = _split_raw(new, tg["refs"] + full)
                if all(c.strip() for c in chunks):
                    n = len(tg["refs"])
                    return [{**base, "op": "replace", "doc": doc, **tg,
                             "new": "\n".join(chunks[:n])},
                            {**base, "op": "insert", "doc": doc, "parent": parent,
                             "newrefs": newrefs, "new": "\n".join(chunks[n:])}]
            return [{**base, "op": "replace", "doc": doc, **tg, "new": new}]

    # insert new unit(s)
    m = re.match(r"^(?P<ref>.*?)\s*a következő (?P<what>.+?)\s+egészül ki\s*:?\s*(?P<tail>.*)$", rest)
    if m and "szövegrész" not in m.group("what"):
        qs = re.findall(r"⟦(\d+)⟧", m.group("tail"))
        parent, part = parse_ref(m.group("ref"))
        what = m.group("what")
        if qs:
            new = "\n".join(q(n) for n in qs)
            if re.search(r"mondattal|mondatokkal", what):
                return [{**base, "op": "append_sentence", "doc": doc, "refs": parent,
                         "part": part, "new": new}]
            if any("MEL" in p for p in parent) and re.search(r"táblázat|\bsor\w*\b|mező", what):
                # an annex's table: njt sets it as a table, not as units
                return [{**base, "op": "unparsed", "why": "melléklet (táblázat)", "doc": doc}]
            newrefs, _ = parse_ref(what)
            if not newrefs and len(parent) == 1 and parent[0].startswith("MEL"):
                # "… 1. melléklete a következő szöveggel egészül ki: „7.51. …”"
                lab = re.match(r"\s*(\d+(?:\.\d+)*[a-z]?)\.\s", new)
                newrefs = [f"PO{lab.group(1).upper()}"] if lab else []
            quoted = list(dict.fromkeys(f"SZ{n.replace('/', '')}" for n in _NEW_SECTION.findall(new)))
            if newrefs and all(r.startswith("SZ") for r in newrefs) and quoted \
                    and (quoted[0], quoted[-1]) == (newrefs[0], newrefs[-1]):
                # "17/A–19. §": the §s between are the ones the quote brings
                newrefs = quoted
            heading: list[list] = []
            if not quoted and not newrefs and re.search(r"fejezetcím|alcím|címmel", what, re.I):
                # a heading alone, placed by a § ("a 18/E. §-át megelőzően a
                # 18/D. §-t követően a következő fejezetcímmel egészül ki")
                ref_txt = m.group("ref")
                anchors = []
                for g in ref_groups(ref_txt):
                    side = re.match(r"\s*(megelőzően|előtt|követően|után)\b", ref_txt[g["end"]:])
                    if side and g["refs"] and g["refs"][0][0].startswith("SZ"):
                        anchors.append([g["refs"][0][0], "before" if side.group(1) in ("megelőzően", "előtt")
                                        else "after"])
                lines = [ln.strip() for ln in new.split("\n") if ln.strip()]
                if anchors and lines:
                    rows = (_new_heading(new, "fejezett")
                            if re.match(r"[IVXLCDM]+(?:/[A-Z])?\. Fejezet", lines[0])
                            else _heading_units(lines, anchors[0][0][2:]))
                    if rows:
                        return [{**base, "op": "insert_heading", "doc": doc,
                                 "anchors": anchors, "heading": rows}]
            if all(r.startswith(("FE", "AC", "RE")) for r in newrefs) \
                    and re.search(r"alcím(?:m|ekk)|fejezet(?:t|ekk)|címmel|résszel", what, re.I):
                # A new subtitle or chapter: what enters the law is its
                # heading and the sections it contains, each under its own
                # number.
                newrefs = quoted
                heading = _new_heading(new, what)
                if heading:     # the §s' own text starts at the first of them
                    new = new[_NEW_SECTION.search(new).start():]
                parent = []
            if newrefs:
                return [{**base, "op": "insert", "doc": doc,
                         "parent": parent[0] if parent else "", "newrefs": newrefs,
                         "new": new, **({"heading": heading} if heading else {})}]

    # a fragment inserted after an existing one
    for mm in re.finditer(r"(?P<ref>[^⟦]*?)(?:az?|a) ⟦(?P<a>\d+)⟧ szövegrész(?:t|e)? követően "
                          r"(?:az?|a) ⟦(?P<b>\d+)⟧ szöveg(?:gel|résszel)", rest):
        tg = _with_groups(ref_groups(mm.group("ref")))
        if tg["refs"]:
            out.append({**base, "op": "insert_text", "doc": doc, **tg,
                        "after": norm(q(mm.group("a"))), "new": norm(q(mm.group("b")))})

    # text replacements, possibly enumerated and chained; an item that names no
    # provision of its own is in the one the list hangs off (its lead)
    last = None
    for label, lead, it in _items(rest):
        prev_end = 0
        if label and _TABLE.search(_refpart(it)):
            out.append({**base, "at": at_item(label), "src": quote_of(label, it, lead),
                        "op": "unparsed", "doc": doc,
                        "why": "melléklet (táblázat)" if "mellékle" in it + lead else "táblázat"})
            continue
        for mm in re.finditer(r"(?:(?:az?|a) )?⟦(\d+)⟧ szövegrész(?:ek)? helyébe (?:az? |a )?⟦(\d+)⟧ "
                              r"szöveg(?:ek)?", it):
            # the references since the last replacement, read with what came
            # before them ("… 5. § (2) bekezdésében …, (3) bekezdésében …")
            tg = _with_groups([g for g in ref_groups(it[:mm.start()]) if g["end"] > prev_end])
            if not tg["refs"] and not prev_end and lead:
                tg = _with_groups(ref_groups(lead))
            if tg["refs"]:
                last = tg
            elif last is None:
                continue
            out.append({**base, "at": at_item(label), "src": quote_of(label, it, lead),
                        "op": "replace_text", "doc": doc, **last,
                        "old": norm(q(mm.group(1))), "new": norm(q(mm.group(2))),
                        "all": "szövegrészek" in mm.group(0)})
            prev_end = mm.end()
    if out:
        return out
    head = rest.split("⟦", 1)[0]
    if "helyett" in rest and "szöveggel" in rest:
        why = "módosított szöveggel hatályba lépés"
    elif re.search(r"(?:egészül ki|lépnek?)\s*:\s*$", rest):
        # the new text is not in quote marks (the bill's typo): it reads as
        # the bill's own provision, so nothing is applied
        why = "az új szöveg nincs idézőjelek között"
    elif re.search(r"\d+(?:/[A-Z])?\. (?:számú )?mellékle", head) and re.search(r"táblázat|mező", head):
        # "… 1. mellékletében foglalt táblázat a következő 14. sorral egészül ki"
        why = "melléklet (táblázat)"
    elif re.search(r"\d+(?:/[A-Z])?\. (?:számú )?mellékle", head):
        why = "melléklet"
    else:
        why = "ismeretlen szerkezet"
    return [{**base, "op": "unparsed", "why": why, "doc": doc}]


def parse_bill(lines: list[dict]) -> dict:
    """A bill's PDF lines → ``{abbr, instructions, quotes, provisions}``."""
    segs = tokenize(body(lines))
    tmpl, quotes = template(segs)
    abbr = abbreviations(tmpl)
    instrs: list[dict] = []
    for at, text in own_provisions(tmpl):
        instrs.extend(parse_instruction(text, quotes, abbr, at))
    return {"abbr": abbr, "instructions": instrs, "quotes": quotes,
            "template": tmpl}


# --- applying ------------------------------------------------------------------

def _subtree_idx(units: list[dict], jh: str) -> list[int]:
    return [i for i, u in enumerate(units)
            if u["jh"] == jh or (u["jh"] or "").startswith(jh + "@")]


_HEADING_CLASSES = ("alcim", "tagoloCim", "tagolo")


def resolve(units: list[dict], ref: str) -> str | None:
    if ref.startswith(("AC<", "AC>")):
        # the subtitle right before (or after) a §
        anchor = resolve(units, ref[3:])
        if not anchor:
            return None
        at = [i for i, u in enumerate(units)
              if u["jh"] == anchor or (u["jh"] or "").startswith(anchor + "@")]
        steps = range(at[0] - 1, -1, -1) if ref[2] == "<" else range(at[-1] + 1, len(units))
        hit = next((k for k in steps if units[k]["cls"] in _HEADING_CLASSES
                    or units[k]["cls"] == "szakasz"), None)
        return units[hit]["jh"] if hit is not None and units[hit]["cls"] != "szakasz" else None
    if ref.startswith("AC="):
        # a subtitle, numbered or not ("XI. Az állam …" keeps its number in
        # its text), by its title
        title = ref[3:].casefold()
        return next((u["jh"] for u in units if u["cls"] in ("alcim", "tagoloCim", "tagolo")
                     and u["jh"] and re.sub(r"^[IVXLCDM\d]+\.\s*", "", norm(u["text"])).casefold()
                     == title), None)
    if ref.startswith("MEL"):
        return _resolve_annex(units, annex_id(ref))
    if "ALF" in ref:
        return _resolve_subchapter(units, ref)
    ids = {u["jh"] for u in units}
    if ref in ids:
        return ref
    # njt ids are canonical (:func:`.njt.canonical`): a § without numbered
    # paragraphs has its points straight under the §, its body under BE0
    alt = re.sub(r"^([^@]+)@BE0@", r"\1@", ref)
    if alt in ids:
        return alt
    return _by_label(units, alt)


def annex_id(ref: str) -> str:
    """A bill's reference into an annex as njt's annex units are addressed
    (:func:`.njt._annex_ids`): ``MEL16@PO3@AP3.1`` → ``ME16@MP3@MP3.1``,
    ``MEL1@RMII@AP3`` → ``ME1@REII@MP3``. Anything else is left as it is."""
    if not ref.startswith("MEL"):
        return ref
    parts = ref.split("@")
    out = ["ME" + parts[0][3:]]
    for p in parts[1:]:
        if p[:2] in ("PO", "AP"):
            out.append("MP" + p[2:])
        elif p.startswith("RM") or p.startswith("FE"):
            out.append("RE" + p[2:])
        else:
            out.append(p)
    return "@".join(out)


def _resolve_annex(units: list[dict], ref: str) -> str | None:
    """An annex unit: by its address, else — when the bill skips a level
    ("1. számú melléklet 4.51. pontja" for 4. pont 4.51. alpont) — the one unit
    of that annex so labelled. A law's only annex ("melléklete") may be
    numbered on njt."""
    ids = {u["jh"] for u in units if u["jh"]}
    if ref in ids:
        return ref
    parts = ref.split("@")
    annex = parts[0]
    if annex not in ids:
        numbered = sorted({j.split("@")[0] for j in ids if re.fullmatch(r"ME[0-9A-Z]+", j.split("@")[0])})
        if annex != "ME" or len(numbered) != 1:
            return None
        annex = numbered[0]
        ref = "@".join([annex] + parts[1:])
        if ref in ids:
            return ref
    if len(parts) < 2:
        return annex
    tail = "@" + parts[-1]
    hits = [j for j in ids if j.startswith(annex + "@") and j.endswith(tail)]
    return hits[0] if len(hits) == 1 else None


def _resolve_subchapter(units: list[dict], ref: str) -> str | None:
    """A sub-chapter ("II. Fejezet 2a. alfejezet", the Áfa tv.'s): njt sets it
    as an unnumbered subtitle reading "2a. alfejezet", its title the subtitle
    after it. Looked for within its chapter, or in the whole law."""
    fe = next((p for p in ref.split("@") if p.startswith("FE")), None)
    num = next(p for p in ref.split("@") if p.startswith("ALF"))[3:].lower()
    lo, hi = 0, len(units)
    if fe:
        lo = next((i for i, u in enumerate(units) if u["jh"] == fe), None)
        if lo is None:
            return None
        hi = next((i for i in range(lo + 1, len(units)) if units[i]["cls"] == "fejezet"), len(units))
    want = re.compile(rf"{re.escape(num)}\.\s*alfejezet", re.I)
    hits = [units[i]["jh"] for i in range(lo, hi)
            if units[i]["cls"] in _HEADING_CLASSES and units[i]["jh"]
            and want.fullmatch(norm(units[i]["text"]))]
    return hits[0] if len(hits) == 1 else None


def _label_norm(label: str) -> str:
    return re.sub(r"[\s/]", "", label or "").lower()


def _by_label(units: list[dict], ref: str, skip: bool = False) -> str | None:
    """A unit found by its labels, step by step under the §: njt's ids do not
    always follow them ("cb)" filed as ``APBB``, "28." and "28/a." both as
    ``PO28``) — the labels are what the bill cites. ``skip``: also through a
    level the bill leaves out ("17. § p) pontja" for 17. § (1) p)), when one
    unit a level down is so labelled — only ever a hint: njt does not carry
    out such an amendment ("… elrendelt módosítás … nem vezethető át")."""
    parts = ref.split("@")
    if len(parts) < 2 or not parts[0].startswith("SZ"):
        return None
    cur = parts[0]
    lo = next((i for i, u in enumerate(units) if u["jh"] == cur), None)
    if lo is None:
        return None
    hi = lo + 1
    while hi < len(units) and (units[hi]["jh"] or "").startswith(cur + "@"):
        hi += 1
    for part in parts[1:]:
        want = _label_norm(ref_label(part) or "")
        depth = cur.count("@") + 1

        def labelled(d: int) -> list[int]:
            return [i for i in range(lo, hi) if (units[i]["jh"] or "").count("@") == d
                    and (units[i]["jh"] or "").startswith(cur + "@")
                    and _label_norm(units[i]["label"]) == want]

        hit = next(iter(labelled(depth)), None)
        if hit is None and skip and want and part[:2] in ("PO", "AP"):
            deeper = labelled(depth + 1)
            hit = deeper[0] if len(deeper) == 1 else None
        if hit is None or not want:
            return None
        cur = units[hit]["jh"]
        lo, hi = hit, hit + 1
        while hi < len(units) and (units[hi]["jh"] or "").startswith(cur + "@"):
            hi += 1
    return cur


# A label that only cites a sub-point in running text ("az ab) alpontban", "a
# 22.1. pont szerinti", "a törvény 3. számú mellékletében") is not one.
_INLINE_LABEL_END = r"(?=\s)(?!\s+(?:(?:al)?pont|bekezdés|§|számú|melléklet|évi|cikk)\w*)"


def _series(label: str) -> list[str]:
    """The labels of an inline list up to ``label``: ``ah)`` → ``aa)`` …
    ``ah)``; ``22.5.`` → ``22.1.`` … ``22.5.``; ``3.`` → ``1.`` … ``3.``."""
    m = re.fullmatch(r"([a-z]*)([a-z])\)", label)
    if m:
        return [f"{m.group(1)}{chr(c)})" for c in range(ord("a"), ord(m.group(2)) + 1)]
    m = re.fullmatch(r"((?:\d+\.)*)(\d+)\.", label)
    if m:
        return [f"{m.group(1)}{k}." for k in range(1, int(m.group(2)) + 1)]
    return [label]


def _inline_span(text: str, label: str) -> tuple[int, int] | None:
    """Where an inline sub-point labelled ``label`` stands in its parent's
    text: from its label to the next one's (or the end). Its label is the
    occurrence that follows the ones before it in the list — the first item
    is the one after the lead's colon, when there is one."""
    def starts(lab: str) -> list[int]:
        pat = re.compile(r"(?<![\w.(§/–-])" + re.escape(lab) + _INLINE_LABEL_END)
        return [m.start() for m in pat.finditer(text)]

    pos = -1
    for k, lab in enumerate(_series(label)):
        cands = [s for s in starts(lab) if s > pos]
        if k == 0 and cands:
            lead = [s for s in cands if s == 0 or text[:s].rstrip().endswith(":")]
            cands = lead or cands
        if cands:
            pos = cands[0]
        elif lab == label:
            return None
    if pos < 0:
        return None
    nxt = _next_label(re.sub(r"[.)]$", "", label).split(".")[-1])
    prefix = label[:label.rfind(".", 0, len(label) - 1) + 1] if label.endswith(".") else ""
    after = [s for n in nxt for s in starts(f"{prefix}{n}{label[-1]}") if s > pos]
    return pos, min(after) if after else len(text)


def _inline(units: list[dict], ref: str) -> tuple[int, int, int] | None:
    """A sub-point the law sets inside its parent's text rather than as a unit
    of its own ("a) … tekintetében: aa) …, ab) …"; "22. … 22.1. …, 22.2. …"):
    ``(index of the parent, start, end)`` of it in the parent's text."""
    if "@" not in ref:
        return None
    parent_ref, last = ref.rsplit("@", 1)
    label = ref_label(last)
    pj = resolve(units, parent_ref)
    if not pj or not label:
        return None
    i = next((k for k, u in enumerate(units) if u["jh"] == pj), None)
    if i is None:
        return None
    span = _inline_span(units[i]["text"], label)
    return (i, *span) if span else None


def _inline_repeal(text: str, s: int, e: int) -> str:
    """The parent's text with an inline sub-point taken out; the last one takes
    the list's closing mark with it ("…, ag) X, ah) Y." → "…, ag) X.")."""
    if e < len(text):
        return norm(text[:s] + text[e:])
    end = re.search(r"[.;:]\s*$", text[s:e])
    head = re.sub(r"[,;]?\s*(?:és|vagy|valamint|illetve)?\s*$", "", text[:s])
    return norm(head + (end.group(0).strip() if end else ""))


def _targets(units: list[dict], jh: str, part: str | None) -> list[int]:
    """The units an instruction acts on: the unit and all under it, or only its
    opening (``ny``) or closing (``za``) text. A § without numbered paragraphs
    keeps its opening text in its ``@BE0`` unit (the § unit holds its title)."""
    idx = _subtree_idx(units, jh)
    if part == "ny":
        own = [i for i in idx if units[i]["jh"] == jh]
        if "@" not in jh:
            body = [i for i in idx if units[i]["jh"] == jh + "@BE0"]
            return body or own
        return own
    if part == "za":
        return [i for i in idx if units[i]["jh"] == jh + "@ZARO"]
    if part == "cim":
        # a § or a subtitle holds its title itself; a chapter's (and an
        # annex's) is its @CIM; a sub-chapter's is the subtitle after it
        own = [i for i in idx if units[i]["jh"] == jh]
        cim = [i for i in idx if units[i]["jh"] == jh + "@CIM"]
        if cim:
            return cim
        if own and re.fullmatch(r"\d+[a-z]?\.\s*alfejezet", norm(units[own[0]]["text"]), re.I) \
                and own[0] + 1 < len(units) and units[own[0] + 1]["cls"] in _HEADING_CLASSES:
            return [own[0] + 1]
        return own
    if not part and jh.startswith(("AC", "FE", "TA")) and "@" not in jh and idx:
        return _heading_span(units, idx[0])
    return idx


# A heading and what it heads: a subtitle runs to the next subtitle or chapter,
# a chapter to the next chapter (njt does not nest a § under either); an
# unnumbered subtitle (njt's tagoló) may stand inside a numbered one.
_HEADS = {"alcim": {"alcim", "fejezet", "resz", "focim", "konyv"},
          "tagoloCim": {"tagoloCim", "tagolo", "alcim", "fejezet", "resz", "focim", "konyv"},
          "tagolo": {"tagoloCim", "tagolo", "alcim", "fejezet", "resz", "focim", "konyv"},
          "fejezet": {"fejezet", "resz", "konyv"}}


def _heading_span(units: list[dict], i: int) -> list[int]:
    """A heading and what it heads — never into the annexes after the law's
    last subtitle or chapter."""
    stop = _HEADS.get(units[i]["cls"])
    if not stop:
        return [i]
    j = i + 1
    while j < len(units) and units[j]["cls"] not in stop and units[j]["cls"] not in njt.ANNEX_CLASSES:
        j += 1
    return list(range(i, j))


def _label_key(jh: str) -> tuple:
    """Sibling order: 4 < 4a < 5; ``SZ14D`` → (14, 'D')."""
    last = jh.split("@")[-1]
    m = re.match(r"([A-Z]+?)(?:\d+:)?(\d*(?:\.\d+)*)([A-Z]*)$", last)
    if not m:
        return ((0,), last)
    return (tuple(int(n) for n in m.group(2).split(".")) if m.group(2) else (0,), m.group(3))


def _unlabelled(text: str, label: str) -> str:
    """A unit's new wording without the label the bill quotes it with."""
    text = norm(text)
    if label and text.startswith(label):
        return text[len(label):].strip()
    return text


def _new_unit(jh: str, text: str) -> dict:
    return {"jh": jh, "cls": "new", "label": "", "text": text, "fn": []}


# --- a quoted provision as the law's units ----------------------------------------
#
# A provision the bill quotes whole (a replaced point with its sub-points, a new
# paragraph with its points, a new §) is rebuilt unit by unit, as njt lays a law
# out: each paragraph, point and sub-point on its own under its label, so the
# full-law view shows it as the law will read rather than as one run of text.
# The bill's PDF starts each of them on a line of its own; a line that merely
# wraps can start with a label too ("a) pontja szerinti …"), so a label only
# opens a unit where the list it belongs to expects it next.

# A unit's label at the start of a quoted line — not a label the line cites
# ("a) pontjában", "(4) bekezdés", "2026. évi", "a) és b) pontja", "a)–c)").
_LINE_LABEL = re.compile(
    r"^\s*(\(\d+(?:/?[a-z]{1,2})?\)|[a-z]{1,4}\)|\d+(?:\.\d+)*(?:/?[a-z])?\.)"
    r"(?=\s|$)(?!\s+(?:(?:al)?pont(?!os)|bekezdés|§|számú|melléklet|évi|cikk|alcím)\w*)"
    r"(?!\s*[–-]\s*\(?\w{1,4}[).])"
    r"(?!\s+(?:és|vagy|illetve|valamint)\s+\(?\w{1,4}[).](?:\s|$))")
_LINE_SECTION = re.compile(r"^\s*((?:\d+:)?\d+(?:/[A-Z]{1,2})?\. §)(?=\s|$)")
_DIGRAPHS = ("cs", "dz", "gy", "ly", "ny", "sz", "ty", "zs")
# A unit's njt class by its kind, when there is no unit of the current text to
# take it from.
_REBUILT_CLS = {"SZ": "szakasz", "BE": "bekezdesNyito", "PO-let": "betusPontNyito",
                "PO-num": "szamosPontNyito", "AP-let2": "ketbetusAlPont",
                "AP-let": "betusAlPont", "AP-dot": "betusAlPont"}


def _next_letters(s: str) -> set[str]:
    """What a lettered list goes on with after ``s``: the next letter, or a
    digraph of the same one ("c)" → "d)", "cs)"; "z)" → "zs)")."""
    base = s[0]
    out = {chr(ord(base) + 1)} if base < "z" else set()
    if len(s) == 1:
        out |= {d for d in _DIGRAPHS if d[0] == base}
    return out


def _list_next(scheme: str, prefix: str, last: str | None) -> set[str]:
    """The labels (as :func:`_label_norm` writes them) a list can go on with:
    its first ones when ``last`` is None. ``prefix``: the parent's letters of a
    two-letter sub-point ("b" for "ba)"), the parent's number of a dotted one
    ("5." for "5.1.")."""
    if scheme == "par":
        if last is None:
            return {"(1)"}
        n, x = re.fullmatch(r"\((\d+)([a-z]*)\)", last).groups()
        nxt = {f"({int(n) + 1})"}
        return nxt | ({f"({n}{t})" for t in _next_letters(x)} if x else {f"({n}a)"})
    if scheme == "let":
        if last is None:
            return {f"{prefix}a)"}
        return {f"{prefix}{t})" for t in _next_letters(last[len(prefix):-1])}
    if scheme == "num":
        if last is None:
            return {"1."}
        n, x = re.fullmatch(r"(\d+)([a-z]*)\.", last).groups()
        nxt = {f"{int(n) + 1}."}
        return nxt | ({f"{n}{t}." for t in _next_letters(x)} if x else {f"{n}a."})
    if scheme == "dot":
        if last is None:
            return {f"{prefix}1."}
        return {f"{prefix}{int(last[len(prefix):-1]) + 1}."}
    return set()


def _child_schemes(kind: str, label: str) -> list[tuple[str, str]]:
    """The lists a unit can hold: ``(scheme, prefix)``. A § its paragraphs (or,
    in its unnumbered text, points); a paragraph lettered or numbered points;
    a lettered point two-letter sub-points; a numbered one lettered or dotted."""
    if kind == "SZ":
        return [("par", "")]
    if kind == "BE":
        return [("let", ""), ("num", "")]
    if kind == "PO-let":
        return [("let", label[:-1])]
    if kind == "PO-num":
        return [("let", ""), ("dot", label)]
    return []


def _label_part(scheme: str, kind: str, label: str) -> str:
    """A rebuilt unit's own part of its njt id: "(2a)" → ``BE2A``, "zs)" →
    ``POZS``, "1/a." → ``PO1A``, "ba)" → ``APBA``, "5.1." → ``AP5.1``."""
    if scheme == "par":
        return "BE" + label[1:-1].upper()
    return kind[:2] + label[:-1].upper()


def _closing_at(lines: list[str], widths: list[int], was: dict | None,
                full: int) -> int | None:
    """Where a list's closing text starts among its last item's lines (its
    first line, the one with its label, excluded), if it has one: after the
    one line that stops short of the margin without ending a sentence — an
    item's last line, where a wrapped one runs on to the margin (``full``) —
    or, where the lines do not tell, at the line from which the text reads
    most like the closing text the provision had (``was``).

    The layout comes first: measured against njt's own layout of the
    provisions adopted bills rebuilt, it finds 31 of 35 closing texts (6
    false), where likeness to the old wording finds 10 — a bill often puts
    a new clause before the old closing words."""
    ks = range(1, len(lines))
    short = [k for k in ks if widths[k - 1] < .8 * full
             and not re.search(r"[.!?]\W*$", lines[k - 1])]
    if len(short) == 1:
        return short[0]
    best, at = .6, None
    for k in ks if was else ():
        r = difflib.SequenceMatcher(None, norm(" ".join(lines[k:])), norm(was["text"]),
                                    autojunk=False).ratio()
        if r >= best:
            best, at = r, k
    return at


def _rebuilt(jh: str, chunk: str, old: list[dict]) -> list[dict] | None:
    """``jh`` and everything under it as njt would lay out the quoted
    ``chunk`` (its line breaks kept): the § with its paragraphs, a paragraph
    with its points, a point with its sub-points, each under its label, and a
    list's closing text (``…@ZARO``, :func:`_closing_at`) apart from its last
    item. A unit the current text has (``old``: its subtree, empty for a
    provision new to the law) is matched by its label and keeps its id and
    class.

    None where the quote cannot be read this surely — it does not start with
    the provision's own label, its lines do not add up to it, two units would
    share an id, or the closing text the provision had cannot be told from its
    last point's — and the caller keeps the quote as one run of text."""
    last = jh.split("@")[-1]
    tag = last[:2]
    if tag not in ("SZ", "BE", "PO", "AP") or not chunk.strip():
        return None
    lines = [ln for ln in chunk.split("\n") if ln.strip()]
    root_old = next((u for u in old if u["jh"] == jh), None)
    m = (_LINE_SECTION if tag == "SZ" else _LINE_LABEL).match(lines[0])
    want = {_label_norm(ref_label(last) or "")} | ({_label_norm(root_old["label"])} if root_old else set())
    if not m or _label_norm(m.group(1)) not in want:
        return None
    label = m.group(1).strip()
    rest = lines[0][m.end():].strip()
    if tag == "SZ":
        kind = "SZ"
    elif tag == "BE":
        kind = "BE"
    elif tag == "PO":
        kind = "PO-let" if label.endswith(")") else "PO-num"
    else:
        kind = "AP-dot" if label[0].isdigit() else "AP-let" if len(label) == 2 else "AP-let2"
    old_by = {(u["jh"].rsplit("@", 1)[0], _label_norm(u["label"])): u
              for u in old if u["jh"] and u["jh"] != jh and u["label"]}

    out: list[dict] = []

    def unit(jh_: str, kind_: str, label_: str, prefix: str) -> dict:
        was = old_by.get((prefix, _label_norm(label_))) if prefix else root_old
        # the bill's label, not njt's spelling of it ("1/a." for "1a."): the
        # units read as the quote
        u = {"jh": was["jh"] if was else jh_,
             "cls": was["cls"] if was else _REBUILT_CLS[kind_],
             "label": label_, "lines": [], "widths": [], "kind": kind_, "was": was}
        out.append(u)
        return u

    root = unit(jh, kind, label, "")
    nxt = 1                         # the first line not read yet
    if kind == "SZ":
        # its title ("[…]"): on the § number's line or the next, maybe wrapped
        head = [rest] if rest else lines[1:2]
        nxt = 1 if rest else 2
        if head and head[0].strip().startswith("["):
            while "]" not in " ".join(head) and nxt < len(lines):
                head.append(lines[nxt])
                nxt += 1
            joined = norm(" ".join(head))
            if "]" in joined:
                end = joined.index("]") + 1
                root["lines"].append(joined[:end])
                root["widths"].append(0)
                rest = joined[end:].strip()
            else:
                nxt = 1
        else:
            nxt = 1

    # each open unit: [unit, its id prefix for children, its lists, the list
    # fixed by its first child, that list's last label]
    def frame(u: dict, prefix: str) -> list:
        return [u, prefix, _child_schemes(u["kind"], _label_norm(u["label"])), None, None]

    stack = [frame(root, root["jh"])]
    sz_body: dict | None = None     # a § without paragraphs: its text (``@BE0``)
    cur = root                      # the unit a line without a label goes on
    # the closing texts the provision has now, by id (njt lists some empty)
    old_close = {u["jh"]: u for u in old if u["jh"].endswith("@ZARO") and u["text"]}
    lost: list[str] = []
    lens = sorted(len(ln.strip()) for ln in lines)
    full = lens[int(len(lens) * .9)]  # how long a line runs when it wraps

    def body() -> dict:
        nonlocal sz_body
        sz_body = {"jh": f"{root['jh']}@BE0", "cls": "bekezdesNyito", "label": "",
                   "lines": [], "widths": [], "kind": "BE", "was": next(
                       (u for u in old if u["jh"] == f"{root['jh']}@BE0"), None)}
        out.append(sz_body)
        # its points are filed under the § itself (njt.canonical)
        stack.append([sz_body, root["jh"], _child_schemes("BE", ""), None, None])
        return sz_body

    def close(frames: list) -> None:
        """These units end here. A list's closing text (``…@ZARO``: "… a)
        X, b) Y⏎ köteles teljesíteni.") stands after its last item on a line
        of its own — the outermost list ending here owns it (a § never closes
        its paragraphs) — and is told from that item's wrapped lines by where
        a line stops short of the margin, or else by what it said before."""
        f = next((f for f in frames if f[3] and f[3][0] != "par"), None)
        if f is None:
            return
        zjh = f"{f[1]}@ZARO"
        was = old_close.get(zjh) or next((u for u in old if u["jh"] == zjh), None)
        at = _closing_at(cur["lines"], cur["widths"], old_close.get(zjh), full)
        if at is None:
            if zjh in old_close:
                lost.append(zjh)
            return
        out.append({"jh": zjh, "cls": was["cls"] if was else (
                        "pontZaro" if f[0]["kind"].startswith("PO") else "bekezdesZaro"),
                    "label": "", "lines": cur["lines"][at:], "widths": cur["widths"][at:],
                    "kind": "ZARO", "was": was})
        del cur["lines"][at:], cur["widths"][at:]

    def take(text: str, width: int) -> None:
        nonlocal cur
        if not text:
            return
        tok = _LINE_LABEL.match(text)
        if tok:
            lab = _label_norm(tok.group(1))
            for depth in range(len(stack) - 1, -1, -1):
                u, prefix, schemes, fixed, prev = stack[depth]
                for scheme, sp in ([fixed] if fixed else schemes):
                    if lab not in _list_next(scheme, sp, prev):
                        continue
                    close(stack[depth + 1:])
                    del stack[depth + 1:]
                    stack[depth][3], stack[depth][4] = (scheme, sp), lab
                    pk = u["kind"] if u is not sz_body else "BE"
                    ck = {"par": "BE", "num": "PO-num", "dot": "AP-dot"}.get(scheme) or (
                        "PO-let" if pk in ("SZ", "BE") else "AP-let2" if pk == "PO-let" else "AP-let")
                    child = unit(f"{prefix}@{_label_part(scheme, ck, lab)}", ck,
                                 tok.group(1).strip(), prefix)
                    child["lines"].append(text[tok.end():].strip())
                    child["widths"].append(width)
                    if not ck.startswith("AP"):
                        stack.append(frame(child, child["jh"]))
                    cur = child
                    return
        if cur is root and kind == "SZ" and stack[0][3] is None:
            cur = body()
        cur["lines"].append(text)
        cur["widths"].append(width)

    take(rest, len(lines[0].strip()))
    for ln in lines[nxt:]:
        take(ln.strip(), len(ln.strip()))
    close(stack)
    if lost:
        # the provision had a closing text and the quote shows none like it
        return None

    rows = []
    for u in out:
        text = norm(" ".join(u["lines"]))
        was = u["was"]
        row = {k: v for k, v in (was or {}).items() if k != "repealed"}
        row.update({"jh": u["jh"], "cls": u["cls"], "label": u["label"], "text": text})
        if not was or was["text"] != text:
            row["fn"] = []
        rows.append(row)
    ids = [r["jh"] for r in rows]
    if len(set(ids)) != len(ids) or njt.flatten(rows, jh) != norm(chunk):
        return None
    return rows


def _rebuilt_or_flat(jh: str, chunk: str, old: list[dict]) -> list[dict]:
    return _rebuilt(jh, chunk, old) or [_new_unit(jh, norm(chunk))]


def _insert_one(units: list[dict], jh: str, text: str) -> None:
    """Insert after the last sibling that sorts before it; a slot njt still
    lists empty (a repealed number being refilled) is reused. ``text``: the
    quote, line breaks kept (:func:`_rebuilt`)."""
    if not units:
        units.extend(_rebuilt_or_flat(jh, text, []))
        return
    idx = _subtree_idx(units, jh)
    if idx and not any(units[i]["text"] for i in idx):
        new = _rebuilt_or_flat(jh, text, [units[i] for i in idx])
        for i in reversed(idx[1:]):
            del units[i]
        units[idx[0]:idx[0] + 1] = new
        return
    prefix = jh.rsplit("@", 1)[0] + "@" if "@" in jh else ""
    depth, kind = jh.count("@"), jh.split("@")[-1][:2]
    pos = None
    for i, u in enumerate(units):
        uj = u["jh"] or ""
        if (uj.count("@") == depth and uj.startswith(prefix)
                and uj.split("@")[-1][:2] == kind and _label_key(uj) <= _label_key(jh)):
            pos = i
    if pos is None:  # a first child: right after its parent's own unit
        pos = next((i for i, u in enumerate(units) if u["jh"] == prefix.rstrip("@")),
                   len(units) - 1)
    end, base = pos, units[pos]["jh"] or ""
    while end + 1 < len(units) and (units[end + 1]["jh"] or "").startswith(base + "@"):
        end += 1
    units[end + 1:end + 1] = _rebuilt_or_flat(jh, text, [])


def _spread(units: list[dict], ins: dict) -> tuple[list[str], list[str | None]]:
    """An instruction's targets with each range written by its ends ("(26)–(29)
    bekezdése", "43–48. alcíme") read off the law: every unit of that kind it
    has between them, the ones inserted since included ((26a), 47/A.)."""
    refs = list(ins["refs"])
    parts = [_part_of(ins, k) for k in range(len(refs))]
    for i, j in reversed(ins.get("ranges") or []):
        a, b = resolve(units, refs[i]), resolve(units, refs[j])
        if not a or not b:
            continue
        between = _siblings_between(units, a, b)
        if between:
            refs[i:j + 1] = between
            parts[i:j + 1] = [parts[i]] * len(between)
    return refs, parts


def _siblings_between(units: list[dict], a: str, b: str) -> list[str]:
    ia = next(i for i, u in enumerate(units) if u["jh"] == a)
    ib = next(i for i, u in enumerate(units) if u["jh"] == b)
    if ib < ia:
        return []
    cls = units[ia]["cls"]
    prefix = a.rsplit("@", 1)[0] + "@" if "@" in a else ""
    depth = a.count("@")
    out: list[str] = []
    for u in units[ia:ib + 1]:
        jh = u["jh"] or ""
        same = (u["cls"] == cls) if not prefix else (jh.startswith(prefix)
                                                    and jh.count("@") == depth)
        if same and jh and jh not in out:
            out.append(jh)
    return out


_TEXT_OPS = ("replace_text", "delete_text", "insert_text")


_DASH = r"\s*[-–—]\s*"


def _fragment(old: str, whole: bool) -> str:
    """A fragment to find; ``whole``: not as part of a longer word — "főispán"
    is not in "főispánt", which a bill lists apart when it means it too.
    A hyphen and a dash are one character here, with or without a space
    around it: bills type „(1)-(1a)” and „76/A– 78.” for njt's "(1)–(1a)"
    and "76/A–78."."""
    if not re.search(r"\w", old):       # a bare dash or mark: as it stands
        pat = re.escape(old)
    else:
        pat = "".join(r"\s?[-–—]\s?" if re.fullmatch(_DASH, p) else r"\s+" if p.isspace()
                      else re.escape(p) for p in re.split(rf"({_DASH}|\s+)", old) if p)
    if whole and re.match(r"\w", old):
        pat = r"(?<!\w)" + pat
    if whole and re.search(r"\w$", old):
        pat += r"(?!\w)"
    return pat


def _first_caseless(pat: str, old: str) -> str:
    """A fragment pattern whose first letter matches in either case."""
    ch = old[:1]
    if not ch.isalpha():
        return pat
    lead = r"(?<!\w)"
    i = pat.find(re.escape(ch), len(lead) if pat.startswith(lead) else 0)
    return pat[:i] + f"[{ch.lower()}{ch.upper()}]" + pat[i + len(re.escape(ch)):] if i >= 0 else pat


# A hyphen typed where the law sets a range with a dash: "(1)-(1b)", "a)-c)",
# "76/E-78." — not one inside a word ("HUN-REN", "1-jétől").
_RANGE_HYPHEN = re.compile(r"(?<=[)\.\dA-Z])\s?-\s?(?=[(\d]|[a-z]{1,3}\))")


def _like_found(new: str, old: str, found: str) -> str:
    """The new wording set the way the law sets the old one: where the law
    sets a range with a dash, the bill's hyphenated ranges take one too."""
    if "–" in found:
        return _RANGE_HYPHEN.sub("–", new)
    return new


def _edit_texts(units: list[dict], idx: list[int], edits: list[dict]) -> list[bool]:
    """Several text edits of one sentence of the bill, made at once.

    "a „főispán” szövegrészek helyébe a „kormánymegbízott” szöveg, a „főispánt”
    szövegrészek helyébe a „kormánymegbízottat” szöveg" — each fragment is
    found in the text as it stood, not as the edit before left it (or the
    first would turn "főispánt" into "kormánymegbízottt" and the second find
    nothing; a swap of two words would make them one). A fragment is matched
    as whole words first, and as it stands only where it is not found so.
    "szövegrész" is one occurrence, "szövegrészek" all of them. Returns
    whether each edit found its fragment."""
    found = [False] * len(edits)
    left = [None if e.get("all") else 1 for e in edits]   # None: no limit
    for whole, caseless in ((True, False), (False, False), (True, True)):
        todo = sorted((k for k, e in enumerate(edits) if e["old"] and not found[k]),
                      key=lambda k: -len(edits[k]["old"]))
        if not todo:
            break
        # last, the first letter in either case: a bill quotes "az új …"
        # from a title that reads "Az új …"
        frag = (lambda o, w: _first_caseless(_fragment(o, w), o)) if caseless else _fragment
        pat = re.compile("|".join(f"(?P<e{k}>{frag(edits[k]['old'], whole)})" for k in todo))

        def sub(m: re.Match) -> str:
            k = int(m.lastgroup[1:])
            if left[k] == 0:
                return m.group(0)
            if left[k]:
                left[k] -= 1
            found[k] = True
            new = _like_found(edits[k]["new"], edits[k]["old"], m.group(0))
            if m.group(0)[:1].isupper() and edits[k]["old"][:1].islower():
                new = new[:1].upper() + new[1:]
            return new

        for i in idx:
            t = units[i]["text"]
            edited = pat.sub(sub, t)
            if edited != t:
                units[i] = {**units[i], "text": norm(edited)}
    return found


def _steps(instrs: list[dict], doc: str) -> list[list[dict]]:
    """The instructions for one law, the text edits of one sentence (same
    provision, same targets) grouped to be made at once."""
    steps: list[list[dict]] = []
    for ins in instrs:
        if ins.get("doc") != doc:
            continue
        prev = steps[-1][-1] if steps else None
        if prev and ins["op"] in _TEXT_OPS and prev["op"] in _TEXT_OPS and all(
                ins.get(f) == prev.get(f) for f in ("at", "src", "refs", "parts", "part", "ranges")):
            steps[-1].append(ins)
        else:
            steps.append([ins])
    return steps


def _annex_place(units: list[dict], parent: str, part: str) -> str:
    """Where a new annex point goes: a numbered one under the point its
    number continues ("7.51." under "7.", where the annex has one)."""
    lab = part[2:]
    if part.startswith("MP") and "." in lab:
        up = "@MP" + lab.rsplit(".", 1)[0]
        hits = [u["jh"] for u in units if (u["jh"] or "").startswith(parent + "@")
                and u["jh"].endswith(up)]
        if len(hits) == 1:
            return f"{hits[0]}@{part}"
    return f"{parent}@{part}"


def _heading_row(row: list) -> dict:
    return {"jh": row[0], "cls": row[1], "label": row[2], "text": row[3], "fn": []}


def _insert_sections(units: list[dict], full: list[str], new: str, res: dict) -> None:
    """New units from a quoted block, one per target; new §s bring the
    subtitles that stand between them ("… révén.\\n155/B. Különös szabályok")."""
    chunks = _split_raw(new, full)
    between: dict[str, list[list]] = {}
    if all(jh.startswith("SZ") for jh in full):
        for k in range(len(full) - 1):
            chunks[k], head = _section_heading(chunks[k])
            if head:
                between[full[k + 1]] = _heading_units(head, full[k + 1][2:])
    for jh, chunk in zip(full, chunks):
        _insert_one(units, jh, chunk)
        res["touched"].append(jh)
    for jh, rows in between.items():
        # the subtitle a new § opens, before it
        at = next((i for i, u in enumerate(units) if u["jh"] == jh), None)
        if at is not None:
            for row in reversed(rows):
                units.insert(at, _heading_row(row))
            res["touched"] += [row[0] for row in rows]


def _replace_block(units: list[dict], ins: dict, res: dict) -> None:
    """A subtitle (or chapter) replaced whole: "Az Szja tv. „Tevékenységi
    kedvezmények” alcíme helyébe a következő alcím lép: „A három vagy több
    gyermeket nevelő anyák kedvezménye 39. § …”". The heading keeps its place
    and takes the new title; the §s it headed give way to the quoted ones,
    which take their numbers' places (a § of the old block not quoted again is
    gone)."""
    jh = resolve(units, ins["refs"][0])
    if not jh:
        res["why"] = _not_found(ins["refs"][0], units)
        return
    at = next(i for i, u in enumerate(units) if u["jh"] == jh)
    span = _heading_span(units, at)
    title_at = next((i for i in span if units[i]["jh"] == f"{jh}@CIM"), at)
    units[title_at] = {**units[title_at], "text": ins["title"]}
    gone = []
    for i in span:
        if i != at and i != title_at:
            if units[i]["cls"] == "szakasz" and units[i]["jh"]:
                gone.append(units[i]["jh"])
            units[i] = {**units[i], "text": "", "repealed": True}
    res["touched"] += [jh] + gone
    _insert_sections(units, ins["newrefs"], ins["new"], res)
    res["ok"] = True


def _insert_heading(units: list[dict], ins: dict, res: dict) -> None:
    """A heading alone, placed by a §: "a 18/E. §-át megelőzően a következő
    fejezetcímmel egészül ki: „II/B. Fejezet …”"."""
    # "a 18/E. §-át megelőzően a 18/D. §-t követően": by whichever the law has
    # (the 18/E. § may be one the bill itself adds later)
    found = next(((jh, side) for ref, side in ins["anchors"]
                  for jh in [resolve(units, ref)] if jh), None)
    if not found:
        res["why"] = _not_found(ins["anchors"][0][0], units)
        return
    idx = _subtree_idx(units, found[0])
    at = idx[0] if found[1] == "before" else idx[-1] + 1
    for row in reversed(ins["heading"]):
        units.insert(at, _heading_row(row))
    res["touched"] += [row[0] for row in ins["heading"]]
    res["ok"] = True


def apply(units: list[dict], instrs: list[dict], doc: str) -> tuple[list[dict], list[dict]]:
    """Apply a bill's instructions for one law. Returns the edited units and a
    log entry per instruction: ``{ins, ok, touched, why}``."""
    base = units
    units = [dict(u) for u in units]
    log: list[dict] = []
    for step in _steps(instrs, doc):
        ins = step[0]
        op = ins["op"]
        if op in _TEXT_OPS:
            _apply_text(units, step, log, base)
            continue
        res = {"ins": ins, "ok": False, "touched": [], "why": None}
        log.append(res)
        if op == "replace_block":
            _replace_block(units, ins, res)
        elif op == "insert_heading":
            _insert_heading(units, ins, res)
        elif op in ("replace", "repeal", "append_sentence"):
            hits = 0
            refs, parts = _spread(units, ins)
            for k, ref in enumerate(refs):
                part = parts[k]
                jh = resolve(units, ref)
                if not jh and op != "append_sentence" and not part:
                    inl = _inline(units, ref)
                    if inl:
                        # a sub-point set inside its parent's text
                        i, s, e = inl
                        t = units[i]["text"]
                        if op == "repeal":
                            units[i] = {**units[i], "text": _inline_repeal(t, s, e)}
                        else:
                            chunk = split_units(ins["new"], refs)[k]
                            units[i] = {**units[i], "text": norm(t[:s] + chunk + " " + t[e:])}
                        res["touched"].append(units[i]["jh"])
                        hits += 1
                        continue
                if not jh:
                    res["why"] = _not_found(ref, units)
                    continue
                if op == "replace":
                    raw = _split_raw(ins["new"], refs)[k]
                    if "@" in jh:   # "27. § (1) …" quoted for a paragraph of § 27
                        raw = re.sub(r"^\s*(?:\d+:)?\d+(?:/[A-Z])?\. §\s*", "", raw)
                    chunk = norm(raw)
                    idx = _subtree_idx(units, jh) if not part else _targets(units, jh, part)
                    if len(idx) == 1:
                        # one unit (a leaf, or only its opening/closing text or
                        # title): its new wording, its place and label kept —
                        # a title quoted under its heading ("MÁSODIK RÉSZ A …")
                        # without the heading
                        u = units[idx[0]]
                        text = _unlabelled(chunk, u["label"])
                        head = next((h["text"] for h in units if h["jh"] == jh), "")
                        if part == "cim" and head and u["jh"] != jh \
                                and text.casefold().startswith(head.casefold()):
                            text = text[len(head):].strip()
                        units[idx[0]] = {**u, "text": text}
                        if u["jh"] and u["jh"] != jh and not u["jh"].startswith(jh + "@"):
                            jh = u["jh"]    # a sub-chapter's title: the subtitle after it
                    elif idx:
                        # several units: rebuilt from the quote, each in its
                        # place (one run of text where that cannot be done)
                        new = _rebuilt_or_flat(jh, raw, [units[i] for i in idx]) if not part \
                            else [_new_unit(jh, chunk)]
                        for i in reversed(idx[1:]):
                            del units[i]
                        units[idx[0]:idx[0] + 1] = new
                    hits += 1
                elif op == "repeal":
                    span = _targets(units, jh, part)
                    for i in span:
                        units[i] = {**units[i], "text": "", "repealed": True}
                    # a subtitle or chapter repealed whole takes its §s with it
                    res["touched"] += [units[i]["jh"] for i in span
                                       if units[i]["cls"] == "szakasz" and units[i]["jh"]]
                    hits += 1
                else:
                    tg = _targets(units, jh, part)
                    if tg:
                        i = tg[-1]
                        units[i] = {**units[i], "text": norm(units[i]["text"] + " " + norm(ins["new"]))}
                        hits += 1
                res["touched"].append(jh)
            res["ok"] = hits > 0 and hits == len(refs)
        elif op == "insert":
            parent = ins["parent"]
            if parent.startswith("MEL"):
                # into an annex: its points as njt's annex units are addressed
                parent = _resolve_annex(units, annex_id(parent))
                if not parent:
                    res["why"] = _not_found(ins["parent"])
                    continue
                full = [_annex_place(units, parent, annex_id("MEL@" + nr).split("@", 1)[1])
                        for nr in ins["newrefs"]]
            else:
                full = [nr if nr.startswith("SZ") or not parent or parent[:2] in ("FE", "AC")
                        else f"{parent}@{nr}" for nr in ins["newrefs"]]
            _insert_sections(units, full, ins["new"], res)
            if ins.get("heading"):
                # a new subtitle or chapter: its heading before its first §
                at = next((i for i, u in enumerate(units) if u["jh"] == full[0]), None)
                if at is not None:
                    for row in reversed(ins["heading"]):
                        units.insert(at, _heading_row(row))
                    res["touched"] += [row[0] for row in ins["heading"]]
            res["ok"] = True
        else:
            res["why"] = ins.get("why") or op
    return units, log


def _not_found(ref: str, units: list[dict] | None = None) -> str:
    why = f"nem található: {njt.unit_label(annex_id(ref)) or ref}"
    meant = _by_label(units, re.sub(r"^([^@]+)@BE0@", r"\1@", ref), skip=True) if units else None
    return f"{why} (talán: {njt.unit_label(meant)})" if meant else why


def _apply_text(units: list[dict], step: list[dict], log: list[dict],
                base: list[dict] | None = None) -> None:
    """One sentence's text edits (:func:`_steps`), on each of its targets.

    A fragment no longer there because an earlier provision of the same bill
    rewrote the unit with the new wording already in it ("6. § (4)" replaces
    27/D. § (8) whole, "17. § k)" then swaps a phrase of the old (8) for what
    the new one says) is taken as made: the bill says it twice."""
    results = [{"ins": ins, "ok": False, "touched": [], "why": None} for ins in step]
    rewritten = {jh for res in log for jh in res["touched"]}
    log += results
    base = base or []
    edits = []
    for ins in step:
        if ins["op"] == "insert_text":
            edits.append({"old": ins.get("after"), "new": f"{ins.get('after')} {ins.get('new')}"})
        else:
            edits.append({"old": ins.get("old"), "all": ins.get("all"),
                          "new": ins.get("new") if ins["op"] == "replace_text" else ""})
    refs, parts = _spread(units, step[0])
    hits = [0] * len(step)
    for k, ref in enumerate(refs):
        jh = resolve(units, ref)
        inl = _inline(units, ref) if not jh and not parts[k] else None
        if inl:
            # a sub-point set inside its parent's text: the edit is made there
            i, s, e = inl
            t = units[i]["text"]
            seg = [{"text": t[s:e]}]
            found = _edit_texts(seg, [0], edits)
            units[i] = {**units[i], "text": norm(t[:s] + seg[0]["text"] + " " + t[e:])}
            jh, label = units[i]["jh"], njt.unit_label(annex_id(ref))
        elif not jh:
            for res in results:
                res["why"] = _not_found(ref, units)
            continue
        else:
            tg = _targets(units, jh, parts[k])
            found = _edit_texts(units, tg, edits)
            label = njt.unit_label(jh)
            again = jh in rewritten or _ancestor_in(jh, rewritten)
            if again:
                found = [ok or bool(e["new"] and e["old"] and any(
                    norm(e["new"]) in units[i]["text"] for i in tg)) for ok, e in zip(found, edits)]
        for res, ok, e in zip(results, found, edits):
            if ok:
                res["touched"].append(jh)
            elif not inl and again and e["old"] and any(
                    re.search(_fragment(e["old"], False), u["text"])
                    for u in base if u["jh"] == jh or (u["jh"] or "").startswith(jh + "@")):
                # in the law as it stands, but another provision of the bill
                # rewrites it first (each starting on its own day, as a rule)
                res["why"] = f"a szövegrészt a javaslat egy másik rendelkezése már módosítja: {label}"
            else:
                res["why"] = f"a szövegrész nem található: {label}"
        hits = [h + ok for h, ok in zip(hits, found)]
    for res, h in zip(results, hits):
        res["ok"] = h > 0 and h == len(refs)


def _ref(jh: str, before: list[dict], after: list[dict]) -> str:
    """How a change names its unit; a subtitle without a number by its title."""
    if re.fullmatch(r"TA~?\w+", jh):
        title = next((u["text"] for u in (*before, *after) if u["jh"] == jh and u["text"]), "")
        return f"„{title}” alcím" if title else "alcím"
    return njt.unit_label(jh)


def _ancestor_in(jh: str, seen: set[str]) -> bool:
    parts = jh.split("@")
    return any("@".join(parts[:k]) in seen for k in range(1, len(parts)))


def _collapse(touched: dict[str, dict]) -> list[dict]:
    """Keep the outermost touched units; a change inside one (a point of a
    paragraph that is also changed) is shown as part of it, its provisions and
    operations merged in so the attribution is not lost."""
    keys = set(touched)
    keep = {jh: c for jh, c in touched.items() if not _ancestor_in(jh, keys - {jh})}
    for jh, c in touched.items():
        if jh in keep:
            continue
        parts = jh.split("@")
        anc = next(("@".join(parts[:k]) for k in range(1, len(parts))
                    if "@".join(parts[:k]) in keep), None)
        if anc:
            for field in ("provisions", "ops"):
                for v in c[field]:
                    if v not in keep[anc][field]:
                        keep[anc][field].append(v)
    return list(keep.values())


def changes(before: list[dict], after: list[dict], log: list[dict]) -> list[dict]:
    """One change per touched unit (merged when several instructions touched it),
    in the law's reading order: ``{jh, ref, before, after, provisions, ops}``."""
    touched: dict[str, dict] = {}
    for res in log:
        for jh in res["touched"]:
            c = touched.setdefault(jh, {"jh": jh, "provisions": [], "ops": []})
            if res["ins"]["at"] not in c["provisions"]:
                c["provisions"].append(res["ins"]["at"])
            if res["ins"]["op"] not in c["ops"]:
                c["ops"].append(res["ins"]["op"])
    keep = _collapse(touched)
    order = {u["jh"]: i for i, u in enumerate(after) if u["jh"]}
    keep.sort(key=lambda c: order.get(c["jh"], len(order)))
    out = []
    for c in keep:
        b, a = njt.flatten(before, c["jh"]), njt.flatten(after, c["jh"])
        if b == a:
            continue
        out.append({**c, "ref": _ref(c["jh"], before, after), "before": b, "after": a})
    return out


# --- attribution from njt (adopted bills) ----------------------------------------

_FN_VERBS = (("hatályon kívül", "repeal"), ("iktatta be", "insert"),
             ("beiktatott", "insert"), ("módosított szöveg", "replace_text"),
             ("módosította", "replace_text"), ("megállapított", "replace"),
             ("megállapította", "replace"))


def _fn_kind(link: dict) -> str:
    """What one act did to a unit, from its footnote's wording around the act."""
    for side in ("after", "before"):
        t = (link.get(side) or "").lower()
        for verb, kind in _FN_VERBS:
            if verb in t:
                return kind
    return "replace"


def attributed_changes(before: list[dict], after: list[dict], act_doc: str) -> list[dict]:
    """The changes an adopted act made, as njt attributes them: every unit of
    the post-amendment state whose footnote names ``act_doc``, with its text on
    both sides and the act's own provision that changed it."""
    cited: dict[str, dict] = {}
    for u in after:
        if not u["jh"]:
            continue
        for fn in u.get("fn") or []:
            for link in fn.get("links") or []:
                if link.get("doc") != act_doc:
                    continue
                c = cited.setdefault(u["jh"], {"jh": u["jh"], "provisions": [], "ops": []})
                prov = njt.unit_label(link.get("jh") or "")
                if prov and prov not in c["provisions"]:
                    c["provisions"].append(prov)
                kind = _fn_kind(link)
                if kind not in c["ops"]:
                    c["ops"].append(kind)
    out = []
    for c in _collapse(cited):
        jh = c["jh"]
        b, a = njt.flatten(before, jh), njt.flatten(after, jh)
        if b == a:
            continue
        out.append({**c, "ref": _ref(jh, before, after), "before": b, "after": a})
    return out
