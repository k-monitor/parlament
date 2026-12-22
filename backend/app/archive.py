"""The archive: every item of the corpus, listed cycle by cycle (SEO-11).

The browse pages open with the newest fifty of thousands, and paging on from there
is a script's doing. So nothing on the site *linked* to a bill of 1996: a crawler
knew its address from the sitemap alone, which is a weak reason to fetch it and no
reason at all to rank it. These pages are the missing links, for a reader as much as
for a crawler: one list per kind of thing and electoral cycle, holding all of it.

    /archive                          what there is, by kind and cycle
    /archive/bills/38                 every törvényjavaslat of the 38th cycle
    /archive/votes/38                 …its months, where the whole is too long to read
    /archive/votes/38/2009-11         and one month of it

One builder serves both the crawlable HTML (og.py) and the API the page is drawn from
(`/api/v1/archive…`), so the two cannot list different things.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException

from .config import settings
from .db import get_db, period_and, period_in_scope
from .publication import HU_MONTHS
from .query_cache import cached_aggregate

# Long enough for any real title, short enough that a handful of 1 900-character ones
# don't make up half a page.
_LABEL_MAX = 200

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


@dataclass(frozen=True)
class Kind:
    """One kind of list.

    `index_sql` selects ``(cycle, month, count)`` over the served cycles: what there is
    to list. `rows_sql` selects one cycle's ``(path, label, date, note)`` and, for a
    `monthly` kind, takes a ``:month`` too (NULL for the undated). Both carry the same
    WHERE as the kind's sitemap section, so everything the sitemap offers is linked.

    `title` is the page's heading; `name` the short form its links use. The English copies
    of both live in the frontend's locales, next to Hungarian ones that must match these.
    `browse` is the page that lists the same things newest first; it links here, and
    where it already lists the whole newest cycle (`whole`), it *is* that cycle's page:
    two addresses for one list of names would only compete with each other."""
    kind: str
    module: str
    name: str
    title: str
    lead: str
    browse: str
    index_sql: str
    rows_sql: str
    whole: bool = False
    monthly: bool = False


def _bills_index(where: str) -> str:
    return f"""SELECT period_number, substr(submitted_date, 1, 7), COUNT(*)
                 FROM bill WHERE {where}{{scope}} GROUP BY 1, 2"""


def _bills_rows(where: str, base: str, extra: str = "") -> str:
    return f"""SELECT '{base}/' || id AS path,
                      CASE WHEN bill_number IS NOT NULL AND title IS NOT NULL
                           THEN bill_number || ' – ' || title
                           ELSE COALESCE(title, bill_number, 'Iromány') END AS label,
                      submitted_date AS date, status AS note
                 FROM bill
                WHERE period_number = :cycle AND {where}{extra}
                ORDER BY submitted_date DESC, id"""


_NOT_BILL = "(main_type IS NULL OR main_type <> 'T')"

# In the order the hub lists them, which is the order of the site's own menu.
KINDS: tuple[Kind, ...] = (
    Kind(
        "sessions", "proceedings", "Ülésnapok", "Parlamenti ülésnapok",
        "A ciklus összes ülésnapja. Mindegyik oldalán ott a nap jegyzőkönyve "
        "felszólalásokra bontva.",
        "/sessions",
        """SELECT period_number, substr(date, 1, 7), COUNT(*) FROM session
            WHERE COALESCE(status, 'published') = 'published'{scope} GROUP BY 1, 2""",
        """SELECT '/sessions/' || id AS path, NULL AS label, date, NULL AS note
             FROM session
            WHERE period_number = :cycle
              AND COALESCE(status, 'published') = 'published'
            ORDER BY date DESC, id DESC"""),
    # Everyone with a page of their own in the cycle: its members, and whoever else
    # spoke in it. The group heading comes from `grp`, the rank of the category.
    Kind(
        "representatives", "representatives", "Képviselők",
        "Országgyűlési képviselők",
        "A ciklus képviselői, nemzetiségi szószólói, és mindenki más, aki "
        "felszólalt: miniszterek, államtitkárok, meghívottak.",
        "/representatives",
        """SELECT period_number, NULL, COUNT(*) FROM (
             SELECT period_number, person_id FROM membership
              WHERE person_id IS NOT NULL{scope}
              UNION
             SELECT period_number, person_id FROM person_stats
              WHERE speech_count > 0 AND period_number IS NOT NULL{scope})
            GROUP BY 1""",
        """SELECT '/representatives/' || p.person_id AS path, p.label, NULL AS date,
                  COALESCE(f.label, CASE WHEN m.pid IS NOT NULL THEN p.nationality END)
                    AS note,
                  CASE WHEN m.pid IS NULL THEN 'speakers'
                       WHEN p.is_advocate = 1 AND m.faction_id IS NULL THEN 'advocates'
                       ELSE 'members' END AS grp
             FROM (SELECT person_id FROM membership WHERE period_number = :cycle
                    UNION
                   SELECT person_id FROM person_stats
                    WHERE period_number = :cycle AND speech_count > 0) w
             JOIN person p ON p.person_id = w.person_id
             LEFT JOIN (SELECT person_id AS pid, MAX(faction_id) AS faction_id
                          FROM membership WHERE period_number = :cycle
                         GROUP BY person_id) m ON m.pid = p.person_id
             LEFT JOIN faction f ON f.id = m.faction_id
            ORDER BY CASE grp WHEN 'members' THEN 0 WHEN 'advocates' THEN 1
                              ELSE 2 END, fold(p.label), p.person_id""",
        whole=True),
    Kind(
        "committees", "committees", "Bizottságok", "Az Országgyűlés bizottságai",
        "A ciklus bizottságai. Mindegyik oldalán ott vannak a tagjai, az ülései és az "
        "általa tárgyalt irományok.",
        "/representatives/committees",
        """SELECT period_number, NULL, COUNT(*) FROM committee
            WHERE parent_id IS NULL{scope} GROUP BY 1""",
        """SELECT '/representatives/committees/' || id AS path, name AS label,
                  NULL AS date, NULL AS note
             FROM committee WHERE period_number = :cycle AND parent_id IS NULL
            ORDER BY ord, id""",
        whole=True),
    Kind(
        "committee-meetings", "committees", "Bizottsági jegyzőkönyvek",
        "Bizottsági ülések jegyzőkönyvei",
        "A ciklus bizottsági ülései, amelyeknek olvasható a jegyzőkönyve.",
        "/representatives/committees",
        """SELECT period_number, substr(held_on, 1, 7), COUNT(*)
             FROM committee_minutes
            WHERE error IS NULL AND speeches > 0{scope} GROUP BY 1, 2""",
        """SELECT '/representatives/committees/meetings/' || m.meeting_id AS path,
                  COALESCE(c.name, m.committee_label, 'Bizottsági ülés') AS label, m.held_on AS date,
                  NULL AS note
             FROM committee_minutes m
             LEFT JOIN committee c ON c.id = m.committee_id
            WHERE m.period_number = :cycle AND m.error IS NULL AND m.speeches > 0
            ORDER BY m.held_on DESC, m.meeting_id"""),
    Kind(
        "bills", "bills", "Törvényjavaslatok", "Törvényjavaslatok",
        "A ciklusban benyújtott összes törvényjavaslat, a sorsával együtt.",
        "/bills",
        _bills_index("main_type = 'T'"),
        _bills_rows("main_type = 'T'", "/bills")),
    Kind(
        "documents", "bills", "Egyéb irományok", "Parlamenti irományok",
        "Kérdések, interpellációk, határozati javaslatok, beszámolók és minden más "
        "iromány. A törvényjavaslatoknak külön listájuk van.",
        "/documents",
        _bills_index(_NOT_BILL),
        _bills_rows(_NOT_BILL, "/documents",
                    " AND substr(submitted_date, 1, 7) IS :month"),
        monthly=True),
    Kind(
        "votes", "votes", "Szavazások", "Parlamenti szavazások",
        "Az Országgyűlés szavazásai, az eredménnyel és a szavazatokkal (igen–nem–"
        "tartózkodás).",
        "/votes",
        """SELECT period_number, substr(vote_datetime, 1, 7), COUNT(*)
             FROM vote WHERE period_number IS NOT NULL{scope} GROUP BY 1, 2""",
        """SELECT '/votes/' || v.id AS path,
                  CASE WHEN vs.bill_number IS NOT NULL AND vs.title IS NOT NULL
                       THEN vs.bill_number || ' – ' || vs.title
                       ELSE COALESCE(vs.title, vs.bill_number, v.subject, 'Szavazás')
                       END AS label,
                  substr(v.vote_datetime, 1, 10) AS date,
                  CASE WHEN v.yes IS NULL OR v.no IS NULL THEN v.result
                       ELSE COALESCE(v.result || ', ', '') || v.yes || '–' || v.no
                            || '–' || COALESCE(v.abstain, 0) END AS note
             FROM vote v
             LEFT JOIN vote_subject vs ON vs.id = (
                  SELECT id FROM vote_subject WHERE vote_id = v.id
                   ORDER BY ord LIMIT 1)
            WHERE v.period_number = :cycle
              AND substr(v.vote_datetime, 1, 7) IS :month
            ORDER BY v.vote_datetime DESC, v.id""",
        monthly=True),
)

_BY_KIND = {k.kind: k for k in KINDS}

# The modules any of which gives the archive something to list (EXT-6).
MODULES = tuple(dict.fromkeys(k.module for k in KINDS))


def month_name(month: str) -> str:
    """"2009-11" → "2009. november"."""
    return f"{month[:4]}. {HU_MONTHS[int(month[5:7])]}"


def path_of(kind: str, cycle: int, month: str | None = None) -> str:
    return f"/archive/{kind}/{cycle}" + (f"/{month}" if month else "")


def _cycles(db: sqlite3.Connection) -> dict[int, str]:
    """The served cycles as the site names them, newest first: {42: "2022–2026"}."""
    return {
        r[0]: f"{r[1][:4]}–{(r[2] or '')[:4]}" for r in db.execute(
            "SELECT number, date_start, date_end FROM electoral_period "
            "WHERE date_start IS NOT NULL"
            + period_and(settings.site_periods, "number")
            + " ORDER BY number DESC")}


def _counts(db: sqlite3.Connection) -> dict[str, dict[int, dict[str | None, int]]]:
    """{kind: {cycle: {month: count}}} of everything there is to list. Memoized per DB
    build: every archive page needs it, to know what else to link to.

    A kind whose table this DB does not have yet lists nothing, as in the sitemap."""
    def compute():
        out = {}
        scope = period_and(settings.site_periods, "period_number")
        for k in KINDS:
            if not settings.module_enabled(k.module):
                continue
            cycles = out[k.kind] = {}
            try:
                rows = db.execute(k.index_sql.replace("{scope}", scope)).fetchall()
            except sqlite3.OperationalError:
                continue
            for cycle, month, count in rows:
                if cycle is not None:
                    cycles.setdefault(cycle, {})[month] = count
        return out

    return cached_aggregate(
        "archive_counts", (settings.site_periods, tuple(settings.enabled_modules)), compute)


def index(db: sqlite3.Connection) -> list[dict]:
    """What the hub lists: each kind with the cycles it has, newest first, and the
    address of each cycle's list."""
    years = _cycles(db)
    newest = next(iter(years), None)
    counts = _counts(db)
    return [
        {"kind": k.kind, "browse": k.browse, "cycles": [
            {"cycle": c, "years": years[c], "count": sum(counts[k.kind][c].values()),
             "path": (k.browse if k.whole and c == newest else path_of(k.kind, c))}
            for c in years if c in counts[k.kind]]}
        for k in KINDS if counts.get(k.kind)]


def paths(db: sqlite3.Connection) -> list[str]:
    """Every archive page but the hub, for the sitemap: only addresses that are a
    page's own, so none of those `index` sends to a browse page."""
    counts = _counts(db)
    out = []
    for entry in index(db):
        for c in entry["cycles"]:
            if c["path"] == entry["browse"]:
                continue
            out.append(c["path"])
            if _BY_KIND[entry["kind"]].monthly:
                out += [path_of(entry["kind"], c["cycle"], m)
                        for m in sorted(filter(None, counts[entry["kind"]][c["cycle"]]),
                                        reverse=True)]
    return out


def _clip(text: str | None) -> str | None:
    if not text or len(text) <= _LABEL_MAX:
        return text or None
    return text[:_LABEL_MAX].rstrip() + "…"


def _rows(db: sqlite3.Connection, k: Kind, cycle: int,
          month: str | None = None) -> list[tuple[str | None, dict]]:
    """One page's rows as ``(group, row)``."""
    out = []
    for r in db.execute(k.rows_sql, {"cycle": cycle, "month": month}):
        row = {"path": r["path"], "label": _clip(r["label"]),
               "date": r["date"][:10] if r["date"] else None, "note": r["note"]}
        group = r["grp"] if "grp" in r.keys() else (r["date"] or "")[:4] or None
        out.append((group, {key: v for key, v in row.items() if v is not None}))
    return out


def page(db: sqlite3.Connection, kind: str, cycle: str | int,
         month: str | None = None) -> dict | None:
    """One archive page, or None where there is none: an unknown kind or cycle, one this
    deployment does not serve (EXT-6, CYC-7), a month with nothing in it.

    `groups` hold rows under a year (or a category of people), or the months of that
    year where the kind is listed month by month. `canonical` is the page's own address,
    or that of the browse page which already is this list."""
    k = _BY_KIND.get(kind)
    if k is None or not str(cycle).isdecimal() or len(str(cycle)) > 4:
        return None
    if month is not None and not (k.monthly and _MONTH_RE.match(month)):
        return None
    cycle = int(cycle)
    counts = _counts(db).get(kind, {}).get(cycle)
    entries = index(db)
    entry = next((e for e in entries if e["kind"] == kind), None)
    here = next((c for c in entry["cycles"] if c["cycle"] == cycle), None) if entry else None
    if not counts or here is None or not period_in_scope(cycle):
        return None
    if month is not None and month not in counts:
        return None

    months = sorted(filter(None, counts))
    groups: dict[str | None, dict] = {}
    if k.monthly and month is None:
        for m in reversed(months):
            groups.setdefault(m[:4], {"key": m[:4], "count": 0, "months": []})
            groups[m[:4]]["months"].append(
                {"month": m, "count": counts[m], "path": path_of(kind, cycle, m)})
            groups[m[:4]]["count"] += counts[m]
        # The few with no date have no month to be under, so they are listed here.
        listed = _rows(db, k, cycle) if None in counts else []
    else:
        listed = _rows(db, k, cycle, month)
        if month is not None:  # one month is one list
            listed = [(month, row) for _, row in listed]
    for key, row in listed:
        group = groups.setdefault(key, {"key": key, "count": 0, "rows": []})
        group["rows"].append(row)
        group["count"] += 1

    at = months.index(month) if month else None
    return {
        "kind": kind, "cycle": cycle, "years": here["years"], "month": month,
        "browse": k.browse,
        "total": counts[month] if month else sum(counts.values()),
        "canonical": path_of(kind, cycle, month) if month else here["path"],
        "groups": list(groups.values()),
        # Newest first, like every list here: "previous" is the month before.
        "previous": months[at - 1] if month and at else None,
        "next": months[at + 1] if month and at + 1 < len(months) else None,
        "cycles": [{"cycle": c["cycle"], "years": c["years"], "path": c["path"]}
                   for c in entry["cycles"]],
        "kinds": [{"kind": e["kind"], "path": c["path"]}
                  for e in entries for c in e["cycles"] if c["cycle"] == cycle],
    }


def heading(p: dict) -> str:
    """"Parlamenti szavazások – 2009. november (2006–2010)": the page's title and its
    heading. Always with the cycle's years, since an election month belongs to two."""
    title = _BY_KIND[p["kind"]].title
    if p["month"]:
        title += " – " + month_name(p["month"])
    return f"{title} ({p['years']})"


def spec(kind: str) -> Kind:
    return _BY_KIND[kind]


router = APIRouter(prefix="/archive", tags=["archive"])


@router.get("")
def archive_index(db: sqlite3.Connection = Depends(get_db)):
    """Milyen listák vannak, fajtánként és ciklusonként. / Which lists there are, by
    kind and electoral cycle."""
    return {"kinds": index(db)}


@router.get("/{kind}/{cycle}")
def archive_cycle(kind: str, cycle: str, db: sqlite3.Connection = Depends(get_db)):
    """Egy ciklus teljes listája; a szavazásoké és irományoké hónapokra bontva. / One
    cycle's whole list, or its months for the kinds listed month by month."""
    return _found(page(db, kind, cycle))


@router.get("/{kind}/{cycle}/{month}")
def archive_month(kind: str, cycle: str, month: str,
                  db: sqlite3.Connection = Depends(get_db)):
    """Egy hónap teljes listája (`2009-11`). / One month's whole list."""
    return _found(page(db, kind, cycle, month))


def _found(p: dict | None) -> dict:
    if p is None:
        raise HTTPException(404, "No such archive page")
    return p
