"""Where the governing side did not vote as one (§4E / SPL-1) — the arithmetic.

Two records say it, and neither says it outright:

* a plenary roll call counts each group's yes / no / abstain;
* a committee's minutes only quote the chair announcing three totals ("11 igen
  szavazattal, 3 nem szavazat ellenében és 7 tartózkodás mellett"), never who cast
  them. But they also list who was in the room, so where the votes outside one
  answer outnumber everybody there who is *not* of the governing side, some of
  them must have been the governing side's own.

The second is a proof, not an estimate: every doubt (a member with no known group,
an opposition member who may not have voted) counts for the governing side being
united. It finds too few, never one that the announced numbers do not force.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Iterable, Optional

# A plenary vote is a split one when at least this share of a governing group's
# votes, and this many of them, went against the group's most common answer. The
# floor on heads keeps two members of a small group from being a "split".
PLENARY_SHARE = 0.10
PLENARY_HEADS = 5

# And a committee vote, when at least this many of the governing side's votes must
# have differed. One could be a miscounted hand or a member the clerk left off the
# attendance list; two need two such slips on the same vote.
COMMITTEE_HEADS = 2

_WORDS = {
    "egy": 1, "két": 2, "kettő": 2, "három": 3, "négy": 4, "öt": 5, "hat": 6,
    "hét": 7, "nyolc": 8, "kilenc": 9, "tíz": 10, "tizenegy": 11, "tizenkét": 12,
    "tizenkettő": 12, "tizenhárom": 13, "tizennégy": 14, "tizenöt": 15,
    "tizenhat": 16, "tizenhét": 17, "tizennyolc": 18, "tizenkilenc": 19, "húsz": 20,
}
_NUM = r"(\d{1,2}|" + "|".join(sorted(_WORDS, key=len, reverse=True)) + r")"
_YES = re.compile(rf"(?<!\w){_NUM}\s+igen\b", re.I)
_BEFORE_YES = 14          # room for "tizenkilenc" and the space after it
_NO = re.compile(rf"(?<!\w){_NUM}\s+(?:nem\b|ellen|szavazat\s+ellen)", re.I)
_ABSTAIN = re.compile(rf"(?<!\w){_NUM}\s+(?:szavazat\w*\s+)?tartózkod", re.I)
_BALLOT = re.compile(r"\(\s*Szavazás", re.I)

# Where a sentence ends: not at "dr.", "T/404. számú" or "44. § (1)".
_STOP = re.compile(r"(?<!\bdr)(?<!\bifj)(?<!\bid)(?<!\bprof)[.!?](?=\s+[^\s])|\n\s*\n", re.I)
_ORDINAL = re.compile(r"\d\.\s+[a-záéíóöőúüű§]")

# A ballot taken again, because the machine's tally could not be what the members
# meant: the first count is then no result.
_REDO = re.compile(
    r"ismételt\w* szavaz|ismét szavaz|újra ?szavaz|szavazzunk újra|újból szavaz|"
    r"(?:megismétel|ismételj)\w*[^.]{0,40}szavaz|szavaz\w*[^.]{0,40}megismétel|\(Sic!\)", re.I)
_REDO_HINTS = ("ismét", "újra", "újból", "sic!")       # what every one of them contains
_REDO_WITHIN = 12         # speeches: a repeat follows within the same exchange

# Votes on the committee's own housekeeping: who speaks for it, who stands in for
# the chair, the order of the day. A nominee abstaining on their own nomination is
# courtesy, and letting a guest speak is a kindness; neither is a disagreement.
_HOUSEKEEPING = re.compile(
    r"előadó|helyettesít|ügyrend|napirend|jegyzőkönyv|vezesse|levezet|"
    r"alelnök\w*\s+(?:megválaszt|választ)|zárt ülés|szünet|időkeret|"
    r"hozzászól|felszólal|szót ad|megadja a szót", re.I)


def governing_by_period(db: sqlite3.Connection) -> dict[int, dict]:
    """The governing groups of each cycle the committee registry covers: their
    labels (casefolded, to compare with) and ids. The registry marks every seat
    held for a governing party, and is the only source here that does; a cycle it
    does not cover has no known governing side and so no splits."""
    try:
        rows = db.execute("""
            SELECT DISTINCT c.period_number AS period, m.faction_name AS label,
                   m.faction_id AS id
              FROM committee_member m JOIN committee c ON c.id = m.committee_id
             WHERE m.governing = 1 AND m.faction_name IS NOT NULL""").fetchall()
    except sqlite3.OperationalError:      # a DB loaded before the registry (EXT-6)
        return {}
    out: dict[int, dict] = {}
    for r in rows:
        side = out.setdefault(r["period"], {"names": [], "folded": set(), "ids": set()})
        if r["label"].casefold() not in side["folded"]:
            side["names"].append(r["label"])
        side["folded"].add(r["label"].casefold())
        if r["id"] is not None:
            side["ids"].add(r["id"])
    return out


def _number(text: str) -> int:
    return int(text) if text.isdigit() else _WORDS[text.lower()]


def _ends(text: str, m: re.Match) -> bool:
    """Whether a stop really closes a sentence, rather than an ordinal's dot."""
    return not (m.start() and _ORDINAL.match(text, m.start() - 1))


def _sentence(text: str, start: int, end: int) -> str:
    """The sentence around text[start:end], without the stage directions the clerk
    put in front of it."""
    lo, hi = 0, len(text)
    window = max(0, start - 500)
    for m in _STOP.finditer(text, window, start):
        if _ends(text, m):
            lo = m.end()
    lo = lo or window
    for m in _STOP.finditer(text, end):
        if _ends(text, m):
            hi = m.end()
            break
    out = re.sub(r"\s+", " ", text[lo:min(hi, end + 600)]).strip()
    # "(Szavazás.) Megállapítom, hogy …", and a direction cut in half by the stop
    # inside it.
    return re.sub(r"^(?:[^()]{0,60}\)\s*|\([^()]*\)\s*)+", "", out)


def _last_redo(text: str) -> int:
    """Where a speech last calls for a vote to be taken again, or -1. The pattern is
    only tried around the words every form of it contains."""
    low, last = text.lower(), -1
    for hint in _REDO_HINTS:
        at = low.rfind(hint)
        while at > last:
            if _REDO.search(text, max(0, at - 90), at + 90):
                last = at
                break
            at = low.rfind(hint, 0, at)
    return last


def _first(rx: re.Pattern, text: str) -> int:
    m = rx.search(text)
    return _number(m.group(1)) if m else 0


def announced(text: str) -> list[dict]:
    """The results a chair read out in one speech: the totals, the sentence that
    gives them, and whether it was housekeeping.

    A result counts only if a ballot was taken for it in the same speech, so one
    recalled from an earlier sitting is not a second vote. Where a chair gives two
    results after one ballot, the second corrects the first; a ballot taken again
    leaves the first without one."""
    if not text:
        return []
    low, counts, at = text.lower(), [], -1
    while (at := low.find("igen", at + 1)) >= 0:       # far cheaper than _YES alone
        m = _YES.search(text, max(0, at - _BEFORE_YES), at + 4)
        if m and m.end() == at + 4 and not low[at + 4:at + 5].isalpha():
            counts.append(m)
    if not counts:
        return []
    ballots = [m.end() for m in _BALLOT.finditer(text)]
    redo = _last_redo(text)
    out: list[dict] = []
    last_ballot = None
    for m in counts:
        ballot = max((b for b in ballots if b <= m.start()), default=None)
        if ballot is None:
            continue
        sentence = _sentence(text, m.start(), m.end())
        found = {"yes": _number(m.group(1)), "no": _first(_NO, sentence),
                 "abstain": _first(_ABSTAIN, sentence), "text": sentence,
                 "housekeeping": bool(_HOUSEKEEPING.search(sentence)),
                 "redone": redo >= m.start() or _last_redo(sentence) >= 0}
        if ballot == last_ballot:
            out[-1] = found
        else:
            out.append(found)
        last_ballot = ballot
    return out


def forced_dissent(yes: int, no: int, abstain: int, others: int) -> int:
    """How many of the governing side's votes must differ from the rest of them,
    given how many of those present (`others`) are not of the governing side."""
    total = yes + no + abstain
    return max(0, min(total - x for x in (yes, no, abstain)) - others)


def split_votes(speeches: Iterable, governing: int, others: int) -> list[dict]:
    """The announced results of one sitting that its governing side cannot have
    voted as one. `speeches` are the sitting's (ord, text) pairs in order;
    `governing` and `others` are how many votes were in the room on either side,
    members and proxies alike."""
    if not governing:
        return []
    speeches = list(speeches)
    redone = [ord_ for ord_, text in speeches if text and _last_redo(text) >= 0]
    out = []
    for ord_, text in speeches:
        for vote in announced(text):
            total = vote["yes"] + vote["no"] + vote["abstain"]
            # More votes than members: the attendance list is short, so it proves
            # nothing.
            if vote["housekeeping"] or vote["redone"] or total > governing + others:
                continue
            if any(ord_ < o <= ord_ + _REDO_WITHIN for o in redone):
                continue
            dissent = forced_dissent(vote["yes"], vote["no"], vote["abstain"], others)
            if dissent >= COMMITTEE_HEADS:
                out.append({"ord": ord_, "yes": vote["yes"], "no": vote["no"],
                            "abstain": vote["abstain"], "text": vote["text"],
                            "dissent": dissent, "governing": governing, "others": others})
    return out
