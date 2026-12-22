#!/usr/bin/env python3
"""Fill the recap workbook with the results of the last run.

  python3 to_xlsx.py                       -> out/parlamonitor wrapped 2026.xlsx
  python3 to_xlsx.py --template other.xlsx

The layout comes from a template: by default the hand-made recap workbook
"parlamonitor wrapped 2026.xlsx" next to this script, which is never modified.
Its sheet names, table positions, table styles, column widths, data validations
and the chart on "06 települések" are kept. Each of its tables is one of the
tables the scripts print, so each is refilled from out/report.txt (the printed
tables of the last run_all.py run). "Sheet10" (every country and place with its
sentence count) is refilled from the 10_countries CSVs.

Emphasis is carried over in three ways:
  - bold on the top rows (top 5 hecklers, top 3 days...) stays with the row;
  - the hand-picked words in bold on "02 év szava", "03 szavak" and
    "04 új szavak" stay bold wherever they land, by value;
  - on "01 tdm" the top 10 by applause are yellow and the top 5 bold.
Derived columns are formulas: the "term: count" labels (03, Sheet10),
share_of_known (08) and share (11).

Not carried over: the template's comments (their threads stay in the template).
Columns a printed table has gained since the template was made (04 as_listed,
09 top_words) are added at the table's right edge.

Needs openpyxl (pip install openpyxl), unlike the data scripts.
"""
from __future__ import annotations

import argparse
import copy
import csv
import re
from datetime import date, datetime, time
from pathlib import Path

import common as c

try:
    from openpyxl import load_workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import PatternFill
    from openpyxl.utils import column_index_from_string, get_column_letter, range_boundaries
    from openpyxl.utils.cell import coordinate_from_string
    from openpyxl.worksheet.table import TableColumn
except ImportError:
    raise SystemExit("to_xlsx.py needs openpyxl: pip install openpyxl")

TEMPLATE = c.HERE / "parlamonitor wrapped 2026.xlsx"

# sheet -> the printed tables on it: (script number, which of its printed
# tables, title cell, header cell).
LAYOUT = {
    "01 tdm": [("01", 0, "B1", "B3"), ("01", 1, "I1", "I3")],
    "02 év szava": [("02", 0, "A1", "A3"), ("02", 1, "I1", "I3")],
    "03 szavak": [("03", 0, "C1", "C3")],
    "04 új szavak": [("04", 0, "A1", "A3")],
    "05 közbeszólások": [("05", 0, "A1", "A2"), ("05", 1, "G1", "G2"),
                         ("05", 2, "M1", "M2"), ("05", 3, "Q1", "Q2")],
    "06 települések": [("06", 0, "A1", "A2"), ("06", 1, "F1", "F2")],
    "07 tvjavaslatok": [("07", 0, "A1", "A3")],
    "08 horoszkóp": [("08", 0, "A1", "A2"), ("08", 1, "E1", "E2")],
    "09 ülésnapok": [("09", 0, "A1", "A3")],
    "10 országok": [("10", 0, "A2", "A4"), ("10", 1, "G2", "G4")],
    "11 beszédek": [("11", 0, "A1", "A3"), ("11", 1, "I1", "I3"), ("11", 2, "N1", "N3")],
}
# Columns whose bold cells are hand picks, kept by value rather than by row.
PICKED = {"02 év szava": ["A", "I"], "03 szavak": ["C"], "04 új szavak": ["A"]}
YELLOW = PatternFill("solid", fgColor="FFFFFF00")
NO_FILL = PatternFill(fill_type=None)

INT = re.compile(r"^-?(0|[1-9]\d*)$")
FLOAT = re.compile(r"^-?(0|[1-9]\d*)\.\d+$")
PCT = re.compile(r"^-?\d+(\.\d+)?%$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MONTH = re.compile(r"^\d{4}-\d{2}$")
DURATION = re.compile(r"^\d+:\d{2}:\d{2}$")
CLOCK = re.compile(r"^\d{2}:\d{2}$")
FORMATS = {"date": "yyyy-mm-dd", "month": "yyyy-mm", "duration": "[h]:mm:ss",
           "clock": "h:mm", "pct": "0.0%"}


# ---------------------------------------------------------------------------
# The printed tables of the last run
# ---------------------------------------------------------------------------

def parse_report(path: Path) -> dict[str, list[dict]]:
    """report.txt -> {"01": [{"title", "header", "rows"}, ...], ...}: each
    script's printed tables in order (a title line, a tab-separated header,
    tab-separated rows, a blank line)."""
    out: dict[str, list[dict]] = {}
    cur, block = None, []

    def flush():
        nonlocal block
        if cur and block:
            title = None if "\t" in block[0] else block.pop(0)
            if block and "\t" in block[0]:
                out[cur].append({"title": title, "header": block[0].split("\t"),
                                 "rows": [line.split("\t") for line in block[1:]]})
        block = []

    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^=== (\d\d)_", line)
        if m:
            flush()
            cur = m.group(1)
            out[cur] = []
        elif cur is not None:
            if not line.strip() or line.startswith(("-> ", "!!! ")):
                flush()
            else:
                block.append(line)
    flush()
    return out


def column_kind(values: list[str]) -> str:
    vals = [v for v in values if v != ""]
    if not vals:
        return "text"
    for kind, pattern in (("int", INT), ("float", FLOAT), ("pct", PCT), ("date", DATE),
                          ("month", MONTH), ("duration", DURATION), ("clock", CLOCK)):
        if all(pattern.match(v) for v in vals):
            return kind
    if all(INT.match(v) or FLOAT.match(v) for v in vals):
        return "float"
    if all(v in ("True", "False") for v in vals):
        return "bool"
    return "text"


def typed(kind: str, v: str):
    if v == "":
        return None
    if kind == "int":
        return int(v)
    if kind == "float":
        return float(v)
    if kind == "pct":
        return float(v[:-1]) / 100
    if kind == "date":
        return date.fromisoformat(v)
    if kind == "month":
        return date(int(v[:4]), int(v[5:7]), 1)
    if kind == "duration":
        h, m, s = (int(x) for x in v.split(":"))
        return (h * 3600 + m * 60 + s) / 86400
    if kind == "clock":
        h, m = (int(x) for x in v.split(":"))
        return time(h, m)
    if kind == "bool":
        return v == "True"
    return ILLEGAL_CHARACTERS_RE.sub("", v)


# ---------------------------------------------------------------------------
# Writing into the template
# ---------------------------------------------------------------------------

def _xy(ref: str) -> tuple[int, int]:
    col, row = coordinate_from_string(ref)
    return column_index_from_string(col), row


def _table_at(ws, col: int, row: int):
    for t in ws.tables.values():
        c0, r0, _c1, _r1 = range_boundaries(t.ref)
        if (c0, r0) == (col, row):
            return t
    return None


def _old_extent(ws, col: int, row: int) -> tuple[int, int]:
    """(last column, last row) of the template's region at this header cell: the
    Excel table's range, or else the filled block below and right of it."""
    t = _table_at(ws, col, row)
    if t:
        _c0, _r0, c1, r1 = range_boundaries(t.ref)
        return c1, r1
    c1 = col
    while ws.cell(row, c1 + 1).value not in (None, ""):
        c1 += 1
    r1 = row
    while any(ws.cell(r1 + 1, j).value not in (None, "") for j in range(col, c1 + 1)):
        r1 += 1
    return c1, r1


def _set_bold(cell, bold: bool) -> None:
    font = copy.copy(cell.font)
    font.b = bold
    cell.font = font


def write_table(ws, title_at: str, head_at: str, table: dict) -> tuple[int, int, int, int]:
    """One printed table into the template region at head_at, its title into
    title_at. New rows and columns take the style of the region's last row or
    column. Returns the new region (first col, header row, last col, last row)."""
    col0, row0 = _xy(head_at)
    old_c1, old_r1 = _old_extent(ws, col0, row0)
    header, rows = table["header"], table["rows"]
    rows = [r + [""] * (len(header) - len(r)) for r in rows]
    new_c1, new_r1 = col0 + len(header) - 1, row0 + len(rows)

    for r in range(row0, max(old_r1, new_r1) + 1):
        for j in range(col0, max(old_c1, new_c1) + 1):
            ws.cell(r, j).value = None
    ws[title_at] = table["title"]

    def styled(r: int, j: int):
        cell = ws.cell(r, j)
        if r > old_r1 or j > old_c1:
            src = ws.cell(min(r, old_r1) if r > row0 else row0, min(j, old_c1))
            cell._style = copy.copy(src._style)
            if j > old_c1 and r > row0:
                _set_bold(cell, False)
                cell.number_format = "General"
        if r > old_r1 and ws.row_dimensions[old_r1].height:
            ws.row_dimensions[r].height = ws.row_dimensions[old_r1].height
        return cell

    for j, h in enumerate(header):
        styled(row0, col0 + j).value = h
    kinds = [column_kind([r[j] for r in rows]) for j in range(len(header))]
    for i, row in enumerate(rows, 1):
        for j, (kind, v) in enumerate(zip(kinds, row)):
            cell = styled(row0 + i, col0 + j)
            cell.value = typed(kind, v)
            if kind == "month" or (kind in FORMATS and cell.number_format == "General"):
                cell.number_format = FORMATS[kind]
    for j in range(old_c1 + 1, new_c1 + 1):          # widths of added columns
        letter = get_column_letter(j)
        if letter not in ws.column_dimensions or not ws.column_dimensions[letter].customWidth:
            longest = max([len(header[j - col0])] + [len(r[j - col0]) for r in rows])
            ws.column_dimensions[letter].width = min(60, longest + 3)

    t = _table_at(ws, col0, row0)
    if t:
        t.ref = f"{get_column_letter(col0)}{row0}:{get_column_letter(new_c1)}{new_r1}"
        t.tableColumns = [TableColumn(id=i, name=str(h)) for i, h in enumerate(header, 1)]
        if t.autoFilter is not None:
            t.autoFilter.ref = t.ref
    return col0, row0, new_c1, new_r1


def _same_word(value, pick) -> bool:
    """A hand pick still matches when the site now lists another form of the same
    coinage: one a prefix of the other, sharing at least 9 letters (the site's
    word normalization turned "kontrollingagyú" into "kontrollingagy" and keeps
    only "telefontokos" of "telefontok")."""
    if value == pick:
        return True
    if not (isinstance(value, str) and isinstance(pick, str)):
        return False
    a, b = sorted((value.lower(), pick.lower()), key=len)
    return len(a) >= 9 and b.startswith(a)


def bold_picks(ws, col: str, row0: int, row1: int, picks: set) -> None:
    j = column_index_from_string(col)
    found = {}
    for r in range(row0 + 1, row1 + 1):
        cell = ws.cell(r, j)
        if cell.value is None:
            continue
        hit = next((p for p in picks if _same_word(cell.value, p)), None)
        _set_bold(cell, hit is not None)
        if hit is not None:
            found.setdefault(hit, []).append(cell.value)
    for p in sorted(picks, key=str):
        forms = found.get(p)
        if not forms:
            print(f"  {ws.title}: hand pick {p!r} is no longer in the table")
        elif p not in forms:
            print(f"  {ws.title}: hand pick {p!r} now listed as {', '.join(map(str, forms))}")


def template_picks(ws, col: str) -> set:
    j = column_index_from_string(col)
    return {cell.value for (cell,) in ws.iter_rows(min_col=j, max_col=j)
            if cell.value is not None and cell.font and cell.font.b}


def widen_list_validations(ws) -> None:
    """A dropdown the template's columns were given (factions: "TISZA,KDNP,Mi
    Hazánk,Fidesz") gets any value the new data puts in its cells, so no cell is
    marked invalid."""
    for dv in ws.data_validations.dataValidation:
        if dv.type != "list" or not dv.formula1 or not dv.formula1.startswith('"'):
            continue
        items = dv.formula1.strip('"').split(",")
        for rng in str(dv.sqref).split():
            for row in ws[rng] if ":" in rng else [[ws[rng]]]:
                for cell in row:
                    v = cell.value
                    if isinstance(v, str) and v and v not in items:
                        items.append(v)
        dv.formula1 = '"' + ",".join(items) + '"'


def refresh_chart(ws, names: list[str]) -> None:
    """The month chart reads its cells; drop the template's cached values (they
    would show the old numbers until a recalculation) and retitle it."""
    for chart in ws._charts:
        for s in chart.series:
            for ref in (s.val and s.val.numRef, s.cat and s.cat.numRef):
                if ref is not None:
                    ref.numCache = None
            for ref in (s.tx and s.tx.strRef, s.cat and s.cat.strRef):
                if ref is not None:
                    ref.strCache = None
        try:
            run = chart.title.tx.rich.p[0].r[0]
            run.t = ", ".join(names[:5]) + ("…" if len(names) > 5 else "")
        except (AttributeError, IndexError, TypeError):
            pass
        # Two things openpyxl's round trip would make visible: minor gridlines
        # the template drew fully transparent (the alpha is dropped), and an
        # empty axis title (written back as the text "None").
        for axis in (chart.x_axis, chart.y_axis):
            axis.minorGridlines = None
            try:
                text = axis.title.tx.rich.p[0].r[0].t
            except (AttributeError, IndexError, TypeError):
                continue
            if text in (None, "", "None"):
                axis.title = None


# ---------------------------------------------------------------------------
# Sheet by sheet
# ---------------------------------------------------------------------------

def fill_sheet(ws, report: dict) -> None:
    picks = {col: template_picks(ws, col) for col in PICKED.get(ws.title, [])}
    regions = []
    for script, k, title_at, head_at in LAYOUT[ws.title]:
        tables = report.get(script) or []
        if k >= len(tables):
            raise SystemExit(f"{ws.title}: printed table {k} of script {script} is not in "
                             "report.txt - did that script fail? Run run_all.py again.")
        regions.append((head_at, tables[k], write_table(ws, title_at, head_at, tables[k])))

    for col, chosen in picks.items():
        for head_at, _t, (c0, r0, c1, r1) in regions:
            if c0 <= column_index_from_string(col) <= c1:
                bold_picks(ws, col, r0, r1, chosen)

    if ws.title == "01 tdm":                  # top 10 by applause yellow, top 5 bold
        _c0, r0, _c1, r1 = regions[0][2]
        for i, r in enumerate(range(r0 + 1, r1 + 1)):
            cell = ws.cell(r, _c0)
            cell.fill = YELLOW if i < 10 else NO_FILL
            _set_bold(cell, i < 5)

    if ws.title == "03 szavak":               # "karácsony: 200" labels beside the table
        c0, r0, _c1, r1 = regions[0][2]
        for r in range(1, max(r1, ws.max_row) + 1):
            ws.cell(r, 1).value = None
        term, hits = get_column_letter(c0), get_column_letter(c0 + 1)
        for r in range(r0 + 1, r1 + 1):
            ws.cell(r, 1).value = f'={term}{r}&": "&{hits}{r}'

    if ws.title == "08 horoszkóp":            # share of the MPs whose sign is known
        c0, r0, _c1, r1 = regions[0][2]
        a, b = get_column_letter(c0), get_column_letter(c0 + 1)
        known = (f'(SUM(${b}${r0 + 1}:${b}${r1})'
                 f'-SUMIF(${a}${r0 + 1}:${a}${r1},"ismeretlen",${b}${r0 + 1}:${b}${r1}))')
        for r in range(r0 + 1, r1 + 1):
            cell = ws.cell(r, c0 + 2)
            unknown = ws.cell(r, c0).value == "ismeretlen"
            cell.value = None if unknown else f"={b}{r}/{known}"
            cell.number_format = "0.00%"

    if ws.title == "11 beszédek":             # each faction's share of the speaking time
        c0, r0, _c1, r1 = regions[2][2]
        t = get_column_letter(c0 + 1)
        for r in range(r0 + 1, r1 + 1):
            cell = ws.cell(r, c0 + 2)
            cell.value = f"={t}{r}/SUM(${t}${r0 + 1}:${t}${r1})"
            cell.number_format = "0.00%"

    if ws.title == "06 települések":
        _c0, _r0, _c1, _r1 = regions[1][2]
        refresh_chart(ws, regions[1][1]["header"][1:])

    widen_list_validations(ws)


def fill_places(ws, since: datetime | None) -> None:
    """Sheet10: every country and place with its sentence count, most named
    first, and a "name: count" label beside each."""
    rows = []
    for name in ("countries.csv", "places.csv"):
        path = c.OUT / "10_countries" / name
        if since and datetime.fromtimestamp(path.stat().st_mtime) < since:
            c.log(f"  WARNING: {path} is older than the last run_all.py run")
        with path.open(newline="", encoding="utf-8") as f:
            rows += [(r["name"], int(r["sentences"])) for r in csv.DictReader(f)]
    rows.sort(key=lambda r: (-r[1], r[0]))
    for r in range(2, max(ws.max_row, len(rows) + 1) + 1):
        for j in (1, 2, 3):
            ws.cell(r, j).value = None
    for r, (name, n) in enumerate(rows, 2):
        ws.cell(r, 1).value = f'=B{r}&": "&C{r}'
        ws.cell(r, 2).value = name
        ws.cell(r, 3).value = n


def run_started(report: Path) -> datetime | None:
    m = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2})", report.read_text().splitlines()[0])
    return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M") if m else None


def main() -> None:
    ap = argparse.ArgumentParser(description="Fill the recap workbook from the last run")
    ap.add_argument("--template", type=Path, default=TEMPLATE)
    ap.add_argument("--out", type=Path, default=None,
                    help="default: out/<template file name>")
    args = ap.parse_args()
    report_path = c.OUT / "report.txt"
    if not report_path.exists():
        raise SystemExit(f"{report_path} not found: run run_all.py first")
    out = args.out or c.OUT / args.template.name
    if out.resolve() == args.template.resolve():
        raise SystemExit("refusing to overwrite the template")

    report = parse_report(report_path)
    wb = load_workbook(args.template)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                cell.comment = None
        if ws.title in LAYOUT:
            fill_sheet(ws, report)
        elif ws.title == "Sheet10":
            fill_places(ws, run_started(report_path))
        else:
            c.log(f"  {ws.title}: not a known sheet, left as in the template")
    wb.save(out)
    print(f"-> {out}   (from {report_path.name} of the run started "
          f"{run_started(report_path):%Y-%m-%d %H:%M})")


if __name__ == "__main__":
    main()
