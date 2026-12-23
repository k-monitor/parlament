"""What a bill changes: in the law, and in itself along the way (BILL-14..16).

For every törvényjavaslat of a cycle this stage produces three things, written
to ``processed/law-changes-<cycle>.json``:

* **The law diff** (BILL-14) — each provision of each law the bill amends, as
  it reads now and as it would read. For a bill that became law it is read off
  njt itself: the time state in force on the promulgation day against the
  newest one, keeping exactly the units whose njt footnote names the new act
  (``method: njt`` — official, exact by construction). For a bill still in
  Parliament there is no such state yet, so the bill's amending instructions
  are applied to njt's newest state (``method: computed``), from the egységes
  javaslat once there is one and from the bill as submitted before that.
  A bill is drafted against the law as it will stand, so the bills Parliament
  has already passed but njt does not carry yet are applied first
  (:class:`PassedBills`, the law's ``includes``). Whatever could not be
  applied is listed in the bill's own words (``unresolved``) rather than
  dropped.
* **The bill's evolution** (BILL-15) — the bill as submitted against the
  egységes javaslat, which is Parliament's own consolidation of the bill with
  the adopted összegző módosító javaslat, provision by provision.
* **Each amendment as a diff** (BILL-16) — every módosító javaslat's points
  with their insertions and deletions, read off the PDF's formatting.

**Cost.** Documents are read once: the PDF is downloaded, its extraction
(:mod:`.pdftext`) cached per URL and the PDF itself discarded, so a parser
change re-runs from disk. njt states are cached by :class:`.njt.NjtStore`.
Each bill's result carries a fingerprint of everything it was computed from,
so an unchanged bill costs no request and almost no CPU on the next pass; an
adopted bill read off njt is final and is never recomputed. A pass spends at
most ``limit`` requests (SCR-4) and leaves the rest for the next one, keeping
the previous result of any bill it did not reach.

**Degradation (SCR-5/SCR-6).** Without PyMuPDF the stage does nothing. A
scanned document (a paper filing) is recorded as one and not parsed; a failed
fetch or parse costs that bill's record, never the pass.
"""

from __future__ import annotations

import difflib
import gzip
import hashlib
import json
import logging
import lzma
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..config import Paths
from ..documents.scrape import document_id
from ..http_client import HttpClient
from . import motions as motion_parser
from . import njt, novella, pdftext

logger = logging.getLogger(__name__)

SOURCE = "parlamonitor-lawdiff"
MAX_PDF_BYTES = 80 * 1024 * 1024
_REFERER = {"Referer": "https://www.parlament.hu/"}
# Amending instructions whose law could not be identified are only shown when
# they plainly name another kind of act; the rest are not amendments of a law
# (a bill's references to its own provisions, a treaty's text).
_SHOWN_UNPARSED = {"rendelet", "melléklet", "melléklet (táblázat)", "táblázat", "hatályon kívül helyezés",
                   "módosított szöveggel hatályba lépés", "hatálybalépés elmarad",
                   "ismeretlen szerkezet", "az új szöveg nincs idézőjelek között"}
# How much of the bill's own wording an unresolved instruction quotes: each
# quote, and the whole entry.
_QUOTE_LIMIT = 600
_TEXT_LIMIT = 900
# Bumped whenever a record gains or changes a field, so every bill is redone
# once instead of keeping the old shape until its documents move.
# 2: each change carries its units as they would read (`afterUnits`) and, when
#    new to the law, the unit of the current text it follows (`anchor`).
# 3: no `afterUnits` for a unit rebuilt from the bill's wording (it is flat).
# 4: the evolution pairs sections by content; a renumbered one says `from`.
# 5: a computed law says which passed bills its base already has (`includes`),
#    and a change of a unit one of them rewrote carries it (`beforeUnits`).
# 6: a provision rebuilt from the bill's wording is laid out unit by unit from
#    its quote's labels (`afterUnits`), flat only where they cannot be read.
RECORD_VERSION = 6
# The same for the amendments alone, which come off their own cached PDFs: a
# change here re-reads those and leaves the law diffs, and njt, be.
# 2: each point says which page of the PDF it starts on (`page`).
AMENDMENTS_VERSION = 2
# How long after promulgation an act njt does not cite yet is taken to be on
# its way there (njt has three working days): past that, an act it still does
# not cite is one it did not carry out, not one it has yet to.
_PROMULGATED_GRACE_DAYS = 14


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- the document cache -----------------------------------------------------------

class DocCache:
    """Extracted documents, one xz JSON per URL and extraction kind.

    Published irományok are static, so an extraction is redone only when
    :data:`.pdftext.EXTRACT_VERSIONS` moves for its kind."""

    def __init__(self, http: HttpClient, root: Path, budget: njt.Budget, *,
                 force: bool = False):
        self.http = http
        self.root = Path(root)
        self.budget = budget
        self.force = force
        self.fetched = 0
        self.reused = 0

    def get(self, url: str, kind: str) -> dict:
        """``{scan, lines}`` (kind ``lines``) or ``{scan, lines}`` of marked runs
        (kind ``marked``); ``{error}`` when the document could not be had."""
        f = self.root / f"{document_id(url)}.{kind}.json.xz"
        if f.exists() and not self.force:
            try:
                cached = json.loads(lzma.decompress(f.read_bytes()))
                if cached.get("extractVersion") == pdftext.EXTRACT_VERSIONS[kind] \
                        and cached.get("url") == url:
                    self.reused += 1
                    return cached
            except (OSError, ValueError, lzma.LZMAError):
                pass
        self.budget.spend()
        got = self.http.get_capped(url, max_bytes=MAX_PDF_BYTES, headers=_REFERER)
        self.http.polite_sleep()
        self.fetched += 1
        if got.over_cap:
            out = {"error": "túl nagy dokumentum"}
        elif got.data is None:
            out = {"error": f"HTTP {got.status}"}
        elif got.data[:5] != b"%PDF-":
            out = {"error": "nem PDF"}
        else:
            pdf = got.data
            scan = pdftext.is_scan(pdf)
            lines = [] if scan else (pdftext.lines(pdf) if kind == "lines"
                                     else pdftext.marked_lines(pdf))
            out = {"scan": scan, "lines": lines}
        out.update(url=url, kind=kind, extractVersion=pdftext.EXTRACT_VERSIONS[kind],
                   fetchedAt=_now_iso())
        # Only a document actually read is kept: a 404 or an error page is asked
        # again on a later pass rather than remembered as the answer.
        if "error" not in out:
            self.root.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_bytes(lzma.compress(json.dumps(out, ensure_ascii=False).encode("utf-8")))
            tmp.replace(f)
        return out


# --- choosing documents ------------------------------------------------------------

def _motions(rec: dict) -> list[dict]:
    return [m for m in (rec.get("detail") or {}).get("motions") or [] if m.get("textUrl")]


def _consolidated(rec: dict) -> dict | None:
    """The latest egységes javaslat — the bill as the House is about to vote on it."""
    cands = [m for m in _motions(rec) if motion_parser.is_consolidated(m.get("type"))]
    return max(cands, key=lambda m: m.get("billNumberSort") or 0) if cands else None


def _amendments(rec: dict) -> list[dict]:
    return sorted((m for m in _motions(rec) if motion_parser.is_amendment(m.get("type"))),
                  key=lambda m: m.get("billNumberSort") or 0)


def _act(rec: dict) -> dict | None:
    """The act a promulgated bill became, as njt names it."""
    h = (rec.get("detail") or {}).get("header") or {}
    number, date = h.get("promulgationNumber"), h.get("promulgationDate")
    if rec.get("status") != "kihirdetve" or not number or not date:
        return None
    try:
        n = novella.roman(str(number).strip().rstrip("."))
    except KeyError:
        return None
    year = int(str(date)[:4])
    doc = njt.doc_id(year, n)
    return {"label": f"{year}. évi {str(number).strip().rstrip('.')}. törvény",
            "docId": doc, "url": njt.law_url(doc), "date": str(date)[:10]}


def _passed(rec: dict) -> bool:
    """Parliament has adopted it: its final vote is behind it."""
    return any(s.get("key") == "ZAROSZAVAZAS" and s.get("done") for s in rec.get("stages") or [])


def _passed_at(rec: dict) -> str:
    """When: its last vote (the final one, or the last of its parts)."""
    votes = (rec.get("detail") or {}).get("votes") or []
    return max((v.get("date") or "" for v in votes), default="")


def _source(rec: dict, docs: DocCache) -> tuple[dict | None, dict | None, dict | None, dict | None]:
    """The text a bill's instructions are read from — its egységes javaslat
    when that is readable, else the bill as submitted — with what it is, and
    both documents: ``(doc, meta, main, egys)``."""
    egys_m = _consolidated(rec)
    main = docs.get(rec["textUrl"], "lines") if rec.get("textUrl") else None
    egys = docs.get(egys_m["textUrl"], "lines") if egys_m else None
    for d, meta in ((egys, egys_m and {"number": egys_m.get("billNumber"),
                                        "url": egys_m.get("textUrl"), "kind": "consolidated"}),
                    (main, {"number": rec.get("billNumber"), "url": rec.get("textUrl"),
                            "kind": "bill"})):
        if d and not d.get("error") and not d.get("scan") and novella.body(d["lines"]):
            return d, meta, main, egys
    return None, None, main, egys


def _cites(units: list[dict], act_doc: str) -> bool:
    """Whether a state carries anything of the act: a footnote names it."""
    return any(link.get("doc") == act_doc for u in units for fn in u.get("fn") or []
               for link in fn.get("links") or [])


def _inserted_again(base: list[dict], start: list[dict], pred: list[dict]) -> set[str]:
    """Units new to njt's text (``base``) in ``start`` that applying a bill to
    it inserted once more: ``pred`` has more units under the id than ``start``."""
    njt_ids = {u["jh"] for u in base if u["jh"]}
    had = Counter(u["jh"] for u in start if u["jh"] and u["jh"] not in njt_ids)
    now = Counter(u["jh"] for u in pred if u["jh"] in had)
    again = {jh for jh in had if now[jh] > had[jh]}
    # the outermost ones: a unit's subtree goes with it
    return {jh for jh in again if not any(jh.startswith(o + "@") for o in again)}


def _within(jh: str | None, roots: set[str]) -> bool:
    return bool(jh) and any(jh == r or jh.startswith(r + "@") for r in roots)


class PassedBills:
    """The cycle's bills Parliament has adopted, for what they will have done
    to a law by the time a later bill amends it.

    A bill is drafted against the law as it will stand, and that includes the
    bills passed before it that njt does not carry yet: one awaiting the
    President's signature (njt carries promulgated acts only) or promulgated in
    the last few days (njt takes a few working days). Read against njt alone,
    an instruction rewriting what such a bill put in finds nothing — T/1127
    rewrites the Ogytv. 146. § (2) as T/914 left it, with a 145/L. § njt does
    not have yet. So a computed law is the bill applied to njt's state with
    these bills applied first, in the order Parliament passed them."""

    def __init__(self, registry: dict, docs: DocCache, *, today: str | None = None):
        today = today or _now_iso()[:10]
        grace = (datetime.fromisoformat(today) - timedelta(days=_PROMULGATED_GRACE_DAYS)) \
            .date().isoformat()
        bills = [r for r in candidates(registry) if _passed(r) and not self._settled(r, grace)]
        self.bills = sorted(bills, key=lambda r: (_passed_at(r), r.get("billNumberSort") or 0))
        self.docs = docs
        self._read: dict[str, tuple[dict | None, dict | None]] = {}

    def _get(self, rec: dict) -> tuple[dict | None, dict | None]:
        bid = rec["billId"]
        if bid not in self._read:
            src, meta = _source(rec, self.docs)[:2]
            self._read[bid] = (novella.parse_bill(src["lines"]) if src else None, meta)
        return self._read[bid]

    @staticmethod
    def _settled(rec: dict, grace: str) -> bool:
        """Promulgated before ``grace``: njt carries it or never will. Without
        the act's own date (a header that lacks it), the final vote's stands
        in — it can only be earlier."""
        if rec.get("status") != "kihirdetve":
            return False
        when = (_act(rec) or {}).get("date") or _passed_at(rec)[:10]
        return not when or when < grace

    def parsed(self, rec: dict) -> dict | None:
        """The bill's instructions, read once per pass."""
        return self._get(rec)[0]

    def key(self, rec: dict) -> list:
        """What applying it depends on, for a later bill's fingerprint: the
        document it was read from, and whether it is an act yet (once it is,
        njt's state may carry it)."""
        return [rec["billId"], self._get(rec)[1], _act(rec)]

    def before(self, rec: dict, doc: str) -> list[tuple[dict, dict]]:
        """``(bill, parsed)`` of each bill passed before ``rec`` (every passed
        one, for a bill still in Parliament) that amends ``doc``."""
        out = []
        for r in self.bills:
            if r["billId"] == rec["billId"]:
                break
            p = self.parsed(r)
            if p and any(ins.get("doc") == doc and ins["op"] not in ("none", "unparsed")
                         for ins in p["instructions"]):
                out.append((r, p))
        return out


# --- one bill -------------------------------------------------------------------

def _fingerprint(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False)
                          .encode("utf-8")).hexdigest()[:20]


def _version_info(v: dict | None) -> dict | None:
    if not v:
        return None
    return {"version": v["version"], "from": (v.get("comingIntoForce") or "")[:10] or None,
            "to": (v.get("expiresOn") or "")[:10] or None}


def _unresolved_entry(ins: dict, quotes: list[str], why: str) -> dict:
    text = novella.restore(ins["src"], quotes, _QUOTE_LIMIT)
    if len(text) > _TEXT_LIMIT:
        text = text[:_TEXT_LIMIT].rsplit(" ", 1)[0] + " …"
    return {"provision": ins["at"], "docId": ins.get("doc"), "reason": why, "text": text}


def _unit_row(u: dict) -> list:
    return [u["jh"], u["cls"], u["label"], u["text"]]


def _placed(c: dict, base_units: list[dict], base_jhs: set[str], after: list[dict],
            pos: dict[str, int], start: list[dict] | None = None) -> dict:
    """What the full-law view needs of a change besides its flattened text: its
    units as they would read (structured, so a replaced § still shows its
    paragraphs and points apart), and for a unit new to the law the unit of the
    current text it follows (``anchor``; "" before the first one).

    A provision the applier rebuilt from the bill's own wording is laid out
    from its quote's labels (:func:`.novella._rebuilt`); where they could not
    be read it is one run of text with its labels inline, with no structure to
    show: no ``afterUnits``, and the view shows the flattened diff.

    When the change was applied to more than the njt state (``start``: the state
    with the passed bills of :class:`PassedBills` applied) and one of them
    rewrote this unit, the view's text — njt's — is not what the change
    changed: ``beforeUnits`` is (and ``anchor`` is still a unit of njt's text,
    the one the view has)."""
    jh = c["jh"]
    sub = njt.subtree(after, jh) if jh else []
    out = dict(c)
    if not any(u["cls"] == "new" for u in sub):
        out["afterUnits"] = [_unit_row(u) for u in sub]
    if start is not None and jh:
        was = [_unit_row(u) for u in njt.subtree(start, jh)]
        if was != [_unit_row(u) for u in njt.subtree(base_units, jh)]:
            out["beforeUnits"] = was
    if jh and jh not in base_jhs:
        anchor = ""
        for u in reversed(after[:pos.get(jh, 0)]):
            if u["jh"] in base_jhs:
                anchor = u["jh"]
                break
        out["anchor"] = anchor
    return out


def _law_entry(doc: str, title: str | None, abbr: str | None, method: str,
               base: dict | None, target: dict | None, changes: list[dict],
               base_units: list[dict], after_units: list[dict], *,
               start_units: list[dict] | None = None,
               includes: list[dict] | None = None) -> dict:
    """``start_units``: what the changes were applied to, when that is more
    than ``base_units`` (the njt state) — the passed bills in ``includes``
    applied first."""
    ver = (target or base or {}).get("version")
    base_jhs = {u["jh"] for u in base_units if u["jh"]}
    pos = {u["jh"]: i for i, u in enumerate(after_units) if u["jh"]}
    # the page's own id of a unit whose id was made canonical (njt.canonical)
    anchors = {u["jh"]: u["anchor"] for u in (*base_units, *after_units)
               if u.get("anchor") and u["jh"]}
    out = {"docId": doc, "title": title, "abbr": abbr, "url": njt.law_url(doc),
           "method": method, "base": base, "target": target,
           "changes": [{**_placed(c, base_units, base_jhs, after_units, pos, start_units),
                        "url": njt.law_url(doc, ver, anchors.get(c["jh"], c["jh"]))}
                       for c in changes]}
    if includes:
        out["includes"] = includes
    return out


def _plan(store: njt.NjtStore, parsed: dict, act: dict | None) -> list[dict]:
    """Which njt states each amended law is read from — cheap (version lists
    only), so a bill's fingerprint is known before anything heavy is loaded.

    An adopted bill compares the state in force on its promulgation day with
    the newest one (where njt attributes its changes — which may be its
    ``3000-01-01`` state, if the act's own start is not set); a pending bill
    is applied to the newest state with a real start date
    (:func:`.njt.newest_scheduled`)."""
    docs: list[str] = []
    for ins in parsed["instructions"]:
        if ins.get("doc") and ins["doc"] not in docs and ins["op"] != "none":
            docs.append(ins["doc"])
    plan = []
    for doc in docs:
        versions = store.versions(doc)
        latest = njt.latest_version(versions) if act else njt.newest_scheduled(versions)
        if not latest:
            plan.append({"doc": doc, "missing": True})
            continue
        before = (njt.version_on(versions, act["date"]) or latest) if act else None
        # every state the law has: a new one (an amendment promulgated) can
        # change the newest state in place, so it must redo the bill
        ids = sorted(v["version"] for v in versions if v.get("version") is not None)
        plan.append({"doc": doc, "latest": latest, "before": before, "ids": ids})
    return plan


def _law_changes(store: njt.NjtStore, parsed: dict, act: dict | None,
                 plan: list[dict], prior: dict | None = None) -> tuple[list, list]:
    """The law half of a bill record: per-law changes and the instructions that
    could not be applied (in the bill's own words).

    ``prior``: per law, the passed bills to apply before a pending bill
    (``[(bill, parsed)]``, :meth:`PassedBills.before`); one whose act the njt
    state already cites is in it and is skipped."""
    instrs = parsed["instructions"]
    quotes = parsed["quotes"]
    doc_abbr = {doc: ab for ab, doc in parsed["abbr"].items()}
    laws: list[dict] = []
    unresolved = [_unresolved_entry(ins, quotes, ins["why"]) for ins in instrs
                  if ins["op"] == "unparsed" and ins.get("why") in _SHOWN_UNPARSED]
    for p in plan:
        doc = p["doc"]
        if p.get("missing"):
            unresolved += [_unresolved_entry(ins, quotes, "a törvény nem érhető el az njt-n")
                           for ins in instrs if ins.get("doc") == doc
                           and ins["op"] not in ("none", "unparsed")]
            continue
        latest = p["latest"]
        whole = [ins for ins in instrs if ins.get("doc") == doc and ins["op"] == "repeal_law"]
        if whole:
            # The whole law is repealed: one change, named by the law's title
            # rather than every one of its provisions shown struck through.
            base_v = p["before"] if act else latest
            base = store.law(doc, base_v["version"])
            title = base["title"]
            laws.append(_law_entry(doc, title, doc_abbr.get(doc), "computed",
                                   _version_info(base_v), None,
                                   [{"jh": "", "ref": "a törvény egésze", "before": title or doc,
                                     "after": "", "provisions": [i["at"] for i in whole],
                                     "ops": ["repeal_law"]}], base["units"], []))
            continue
        if act:
            before = store.law(doc, p["before"]["version"])
            after = store.law(doc, latest["version"])
            found = novella.attributed_changes(before["units"], after["units"], act["docId"])
            if found:
                laws.append(_law_entry(doc, after["title"] or before["title"], doc_abbr.get(doc),
                                       "njt", _version_info(p["before"]), _version_info(latest),
                                       found, before["units"], after["units"]))
                continue
            # njt has not caught up with the act yet (it has three working days):
            # apply the final text to the state it amended, until it does.
            base_v, base = p["before"], before
        else:
            base_v, base = latest, store.law(doc, latest["version"])
        start, applied = base["units"], []
        for bill, bill_parsed in (prior or {}).get(doc, []):
            bill_act = _act(bill)
            if bill_act and _cites(base["units"], bill_act["docId"]):
                continue
            start, blog = novella.apply(start, bill_parsed["instructions"], doc)
            touched = {jh for res in blog if res["ok"] for jh in res["touched"] if jh}
            if touched:
                applied.append(({"billId": bill["billId"], "number": bill.get("billNumber"),
                                 "act": (bill_act or {}).get("label")}, touched))
        pred, log = novella.apply(start, instrs, doc)
        again = _inserted_again(base["units"], start, pred) if applied else set()
        if again:
            # A number a passed bill has taken and this one inserts as well
            # (drafted before it; the House renumbers one of the two): this
            # bill's own provision, as new to njt's text — not both run
            # together under the one number.
            start = [u for u in start if not _within(u["jh"], again)]
            pred, log = novella.apply(start, instrs, doc)
        includes = [entry for entry, touched in applied
                    if any(not _within(jh, again) for jh in touched)]
        changes = novella.changes(start, pred, log)
        unresolved += [_unresolved_entry(res["ins"], quotes, res["why"] or "nem alkalmazható")
                       for res in log
                       if not res["ok"] and res["ins"]["op"] not in ("none", "unparsed")]
        if changes:
            laws.append(_law_entry(doc, base["title"], doc_abbr.get(doc), "computed",
                                   _version_info(base_v), None, changes,
                                   base["units"], pred,
                                   start_units=start if includes else None,
                                   includes=includes))
    # Where njt itself shows what the act changed in a law, what our parser
    # could not read of the same law is beside the point.
    official = {law["docId"] for law in laws if law["method"] == "njt"}
    seen: set[tuple] = set()
    kept = []
    for u in unresolved:
        key = (u["provision"], u["reason"], u["text"])
        if u["docId"] in official or key in seen:
            continue          # one item with two failed replacements is one entry
        seen.add(key)
        kept.append(u)
    return laws, kept


def _provisions(lines: list[dict]) -> list[tuple[str, str]]:
    """A bill text's own sections, quotes restored: ``[("1. §", text), …]``."""
    tmpl, quotes = novella.template(novella.tokenize(novella.body(lines)))
    out = []
    for key, text in novella.own_sections(tmpl):
        out.append((key or "cím", novella.norm(novella.restore(text, quotes))))
    return out


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


def _similar(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / len(wa | wb) if wa or wb else 1.0


# How alike two sections must be to be read as one section reworded rather
# than one dropped and another added.
_SAME_SECTION = 0.35


def _pair_up(a: list[tuple[str, str]], b: list[tuple[str, str]]) -> list[tuple[int | None, int | None]]:
    """The two texts' sections paired, in order: ``(i, j)`` one section in both,
    ``(i, None)`` dropped, ``(None, j)`` added.

    Sections are matched by what they say, not by their number: a § the
    egységes javaslat inserts or drops renumbers every one after it, and
    comparing "78. §" with "78. §" would then set each against its neighbour.
    Identical sections pair first, wherever they stand; between them the rest
    pair in order by their words in common."""
    sm = difflib.SequenceMatcher(None, [t for _, t in a], [t for _, t in b], autojunk=False)
    out: list[tuple[int | None, int | None]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            out += list(zip(range(i1, i2), range(j1, j2)))
            continue
        # in-order matching that keeps the most likeness (an LCS weighted by it)
        n, m = i2 - i1, j2 - j1
        # a section that keeps its number needs less in common to be the same
        # one rewritten (rather than one dropped and another added under it)
        sim = [[_similar(a[i1 + x][1], b[j1 + y][1]) + (0.25 if a[i1 + x][0] == b[j1 + y][0] else 0)
                for y in range(m)] for x in range(n)]
        best = [[0.0] * (m + 1) for _ in range(n + 1)]
        for x in range(n - 1, -1, -1):
            for y in range(m - 1, -1, -1):
                take = sim[x][y] + best[x + 1][y + 1] if sim[x][y] >= _SAME_SECTION else -1
                best[x][y] = max(take, best[x + 1][y], best[x][y + 1])
        x = y = 0
        while x < n or y < m:
            if x < n and y < m and sim[x][y] >= _SAME_SECTION \
                    and best[x][y] == sim[x][y] + best[x + 1][y + 1]:
                out.append((i1 + x, j1 + y)); x += 1; y += 1
            elif x < n and (y == m or best[x][y] == best[x + 1][y]):
                out.append((i1 + x, None)); x += 1
            else:
                out.append((None, j1 + y)); y += 1
    return out


def _evolution(main: dict, egys: dict, rec: dict, egys_motion: dict) -> dict | None:
    a = _provisions(main["lines"])
    b = _provisions(egys["lines"])
    if len(a) < 2 or len(b) < 2:
        return None
    changed, unchanged = [], 0
    for i, j in _pair_up(a, b):
        ka, ta = a[i] if i is not None else (None, "")
        kb, tb = b[j] if j is not None else (None, "")
        if ta == tb:
            unchanged += 1
            continue
        entry = {"key": kb or ka, "before": ta, "after": tb}
        if ka and kb and ka != kb:
            entry["from"] = ka       # renumbered: what it was in the bill as submitted
        changed.append(entry)
    return {"from": {"number": rec.get("billNumber"), "url": rec.get("textUrl")},
            "to": {"number": egys_motion.get("billNumber"), "url": egys_motion.get("textUrl"),
                   "type": egys_motion.get("type")},
            "provisions": changed, "unchanged": unchanged}


def _read_amendments(amends: list[dict], docs: DocCache) -> list[dict]:
    """Each amendment of a bill, point by point (BILL-16)."""
    out = []
    for m in amends:
        got = docs.get(m["textUrl"], "marked")
        entry = {"number": m.get("billNumber"), "type": m.get("type"), "url": m["textUrl"],
                 "scan": bool(got.get("scan")), "error": got.get("error"), "points": []}
        if not got.get("scan") and not got.get("error"):
            res = motion_parser.parse(got["lines"])
            entry["points"] = res["points"]
            entry["marked"] = res["marked"]
        out.append(entry)
    return out


def _with_amendments(previous: dict, amends: list[dict], docs: DocCache) -> dict:
    """A record that still stands, its amendments read again if the reading of
    those has changed since (:data:`AMENDMENTS_VERSION`). One that cannot be had
    this time leaves the record as it was, for a later pass to try."""
    if previous.get("amendmentsVersion") == AMENDMENTS_VERSION:
        return previous
    again = _read_amendments(amends, docs)
    had = {a["number"] for a in previous.get("amendments") or [] if not a.get("error")}
    if any(a["error"] and a["number"] in had for a in again):
        return previous
    return {**previous, "amendments": again, "amendmentsVersion": AMENDMENTS_VERSION}


def build_record(rec: dict, docs: DocCache, store: njt.NjtStore, previous: dict | None,
                 *, force: bool = False, passed: PassedBills | None = None) -> dict:
    """Everything this stage says about one bill. Raises :class:`njt.BudgetExhausted`
    when the pass runs out of requests before the record is complete.

    ``passed``: the cycle's passed bills, applied before a bill that is not an
    act yet (none: the bill alone)."""
    act = _act(rec)
    egys_m = _consolidated(rec)
    amends = _amendments(rec)
    doc_key = [rec.get("textUrl"), egys_m and egys_m.get("textUrl"),
               [m["textUrl"] for m in amends], rec.get("status"), act]
    versions = [novella.PARSER_VERSION, pdftext.EXTRACT_VERSIONS, njt.PARSE_VERSION,
                RECORD_VERSION]
    # An adopted bill read off njt is final: same documents, same code → reuse.
    if not force and previous and previous.get("final") \
            and previous.get("docKey") == _fingerprint(doc_key, versions):
        return _with_amendments(previous, amends, docs)

    src_doc, src_meta, main, egys = _source(rec, docs)
    # "No diff because the text is a scan" — not "some document was a scan":
    # a scanned original with a born-digital egységes javaslat still has one.
    scan = src_doc is None and any(d and d.get("scan") for d in (main, egys))

    parsed = novella.parse_bill(src_doc["lines"]) if src_doc else None
    plan = _plan(store, parsed, act) if parsed else []
    prior = {p["doc"]: passed.before(rec, p["doc"]) for p in plan
             if not act and passed and not p.get("missing")}
    used = [[p["doc"], p.get("before") and p["before"]["version"],
             p.get("latest") and p["latest"]["version"], p.get("ids"),
             [passed.key(b) for b, _ in prior.get(p["doc"], [])]]
            for p in plan]
    fingerprint = _fingerprint(doc_key, versions, used)
    if not force and previous and previous.get("fingerprint") == fingerprint:
        return _with_amendments(previous, amends, docs)
    laws, unresolved = _law_changes(store, parsed, act, plan, prior) if parsed else ([], [])

    evolution = None
    if main and egys and not main.get("scan") and not egys.get("scan") \
            and not main.get("error") and not egys.get("error"):
        evolution = _evolution(main, egys, rec, egys_m)

    amendments = _read_amendments(amends, docs)

    final = bool(act) and bool(laws) and all(l["method"] == "njt" for l in laws)
    stats = {}
    if parsed:
        ops = [i["op"] for i in parsed["instructions"]]
        stats = {"instructions": sum(op not in ("none",) for op in ops),
                 "unparsed": ops.count("unparsed"),
                 "changes": sum(len(l["changes"]) for l in laws),
                 "unresolved": len(unresolved)}
    return {
        "billId": rec["billId"], "billNumber": rec.get("billNumber"),
        "computedAt": _now_iso(),
        "docKey": _fingerprint(doc_key, versions),
        "fingerprint": fingerprint,
        "final": final,
        "source": src_meta, "scan": scan,
        "act": act, "laws": laws, "unresolved": unresolved,
        "evolution": evolution, "amendments": amendments,
        "amendmentsVersion": AMENDMENTS_VERSION, "stats": stats,
    }


# --- the pass ----------------------------------------------------------------------

def candidates(registry: dict) -> list[dict]:
    """The registry's törvényjavaslatok that have a text to read, in the order a
    budgeted pass should take them: bills still in Parliament first (nothing
    else answers what they would change), newest first; then the adopted ones,
    most recently promulgated first."""
    bills = [r for r in registry.get("data") or []
             if r.get("billId") and r.get("mainType") == "T" and r.get("textUrl")]
    pending = sorted((r for r in bills if r.get("status") != "kihirdetve"),
                     key=lambda r: r.get("submittedDate") or "", reverse=True)
    adopted = sorted((r for r in bills if r.get("status") == "kihirdetve"),
                     key=lambda r: ((r.get("detail") or {}).get("header") or {})
                     .get("promulgationDate") or "", reverse=True)
    return pending + adopted


def fetch_law_changes(http: HttpClient, paths: Paths, cycle: int, registry: dict, *,
                      limit: int | None = None, force: bool = False,
                      only: set[str] | None = None) -> dict:
    """Compute (or reuse) every bill's record; returns the processed registry.

    ``limit`` caps the requests of this pass (``None`` = no cap); ``only``
    restricts the pass to some bill numbers (a hand-run check of one bill)."""
    previous = load_previous(paths, cycle) or {}
    prev_by_id = {r["billId"]: r for r in previous.get("data") or []}
    if not pdftext.available():
        logger.warning("PyMuPDF is not installed — law changes cannot be computed; "
                       "keeping %d previous record(s)", len(prev_by_id))
        return {"meta": {**(previous.get("meta") or {}), "cycle": cycle,
                         "pymupdf": False}, "data": list(prev_by_id.values())}

    budget = njt.Budget(limit)
    docs = DocCache(http, paths.lawdiff_docs_dir(cycle), budget, force=force)
    store = njt.NjtStore(http, paths.njt_dir(), budget=budget)
    passed = PassedBills(registry, docs)
    records: dict[str, dict] = {}
    computed = reused = errors = pending = 0
    for rec in candidates(registry):
        if only and rec.get("billNumber") not in only:
            if rec["billId"] in prev_by_id:
                records[rec["billId"]] = prev_by_id[rec["billId"]]
            continue
        prev = prev_by_id.get(rec["billId"])
        if budget.exhausted:
            if prev:
                records[rec["billId"]] = prev
            pending += 1
            continue
        try:
            out = build_record(rec, docs, store, prev, force=force, passed=passed)
        except (njt.BudgetExhausted, njt.Unavailable) as e:
            if isinstance(e, njt.Unavailable):
                logger.warning("Law changes for %s postponed: %s", rec.get("billNumber"), e)
            if prev:
                records[rec["billId"]] = prev
            pending += 1
            continue
        except Exception:                                    # noqa: BLE001 (SCR-5)
            logger.exception("Law changes for %s failed", rec.get("billNumber"))
            if prev:
                records[rec["billId"]] = prev
            errors += 1
            continue
        if prev and prev.get("fingerprint") == out.get("fingerprint"):
            # The law diff stands; at most the amendments were read again.
            records[rec["billId"]] = (
                prev if prev.get("amendmentsVersion") == AMENDMENTS_VERSION else out)
            reused += 1
        else:
            records[rec["billId"]] = out
            computed += 1
    data = sorted(records.values(), key=lambda r: r.get("billNumber") or "")
    counts = {
        "bills": len(data),
        "withChanges": sum(1 for r in data if r.get("laws")),
        "laws": sum(len(r.get("laws") or []) for r in data),
        "changes": sum(len(l["changes"]) for r in data for l in r.get("laws") or []),
        "unresolved": sum(len(r.get("unresolved") or []) for r in data),
        "amendments": sum(len(r.get("amendments") or []) for r in data),
        "points": sum(len(a.get("points") or []) for r in data for a in r.get("amendments") or []),
        "computed": computed, "reused": reused, "errors": errors, "pending": pending,
        "requests": budget.spent, "documentsFetched": docs.fetched,
    }
    logger.info("Law changes cycle %s: %d bill(s) (%d computed, %d reused, %d pending, "
                "%d error(s)) — %d law(s), %d change(s), %d amendment point(s); %d request(s)",
                cycle, counts["bills"], computed, reused, pending, errors, counts["laws"],
                counts["changes"], counts["points"], budget.spent)
    return {"meta": {"cycle": cycle, "source": SOURCE, "scrapedAt": _now_iso(),
                     "pymupdf": True, "limit": limit, "counts": counts},
            "data": data}


def content_fingerprint(registry: dict) -> str:
    """What the loader would see — the records minus their timestamps — so a
    pass that changed nothing does not rewrite the file."""
    rows = [{k: v for k, v in r.items() if k != "computedAt"}
            for r in registry.get("data") or []]
    return _fingerprint(rows)


def load_previous(paths: Paths, cycle: int) -> dict | None:
    f = paths.law_changes_file(cycle)
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("Could not read %s (%s)", f, e)
        return None


# --- the laws' own text (the full-law view) ---------------------------------------

def _texts_meta(f: Path) -> dict | None:
    """The first line of a law-texts file — its meta — without reading the rest."""
    try:
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            return json.loads(fh.readline()).get("meta")
    except (OSError, ValueError, EOFError):
        return None


def save_law_texts(paths: Paths, cycle: int, registry: dict) -> bool:
    """Every njt state a law diff of this cycle was read against, whole, so the
    site can show a change inside the law it amends (BILL-14 full view).

    ``processed/law-texts-<cycle>.jsonl.gz``: a meta line, then one state per
    line as ``{docId, version, title, units: [[jh, cls, label, text], …]}``. One
    line per state lets the loader stream a file of a hundred-odd megabytes of
    text. The states are read from the njt cache only (never a request: a state
    a diff was computed against is on disk), and the file is rewritten only
    when the set of states — or how they are parsed — changed, since a pass
    usually moves neither. Returns whether it was written."""
    wanted = sorted({(law["docId"], law["base"]["version"])
                     for r in registry.get("data") or []
                     for law in r.get("laws") or []
                     if (law.get("base") or {}).get("version") is not None})
    out = paths.law_texts_file(cycle)
    root = paths.njt_dir()
    # A state is on disk when its page is: the parse is redone from it if need be.
    cached = [(doc, ver) for doc, ver in wanted if (root / doc / f"v{ver}.html.xz").exists()]
    store = njt.NjtStore(None, root, budget=njt.Budget(None))
    # a future state fetched again (njt regenerates them) is a new text
    fp = _fingerprint([(doc, ver, store.fetched_at(doc, ver)) for doc, ver in cached],
                      njt.PARSE_VERSION)
    if out.exists() and (_texts_meta(out) or {}).get("fingerprint") == fp:
        return False
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    n = 0
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as fh:
        fh.write(json.dumps({"meta": {"cycle": cycle, "source": SOURCE, "fingerprint": fp,
                                      "writtenAt": _now_iso()}}) + "\n")
        for doc, ver in cached:
            try:
                law = store.law(doc, ver, offline=True)
            except (OSError, ValueError, lzma.LZMAError) as e:
                logger.warning("njt %s.%s unreadable from the cache (%s)", doc, ver, e)
                continue
            if law is None:
                continue
            fh.write(json.dumps({"docId": doc, "version": ver, "title": law["title"],
                                 "units": [_unit_row(u) for u in law["units"]]},
                                ensure_ascii=False) + "\n")
            n += 1
    tmp.replace(out)
    logger.info("Wrote %s (%d law state(s); %d not in the njt cache)",
                out, n, len(wanted) - n)
    return True


def save_law_changes(paths: Paths, cycle: int, registry: dict) -> None:
    out = paths.law_changes_file(cycle)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(json.dumps(registry, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out)
    logger.info("Wrote %s (%d bills)", out, len(registry.get("data") or []))
