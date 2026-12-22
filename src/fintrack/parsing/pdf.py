"""PDF statements: try several table-extraction strategies; the balance check picks the winner."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from ..util import parse_amount, parse_date
from .grid import SUMMARY, classify_header, map_header
from .model import PasswordRequired, StatementError

Grid = list[list[Any]]

_TABLE_SETTINGS = [
    # ruled tables (cell borders drawn) - most bank PDFs
    ("pdf-lines", {"vertical_strategy": "lines", "horizontal_strategy": "lines"}),
    # only horizontal rules between rows
    ("pdf-hlines", {"vertical_strategy": "text", "horizontal_strategy": "lines"}),
]
_LABEL_GAP = 6.0  # points; words closer than this belong to the same header label


def _is_password_error(exc: BaseException) -> bool:
    seen = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        name = type(e).__name__.lower()
        if "password" in name or "password" in str(e).lower() or "encrypt" in str(e).lower():
            return True
        e = e.__cause__ or e.__context__
    return False


def open_pdf(path: Path, passwords: list[str]):
    """Open it with the first password that fits."""
    import pdfplumber

    for password in passwords or [""]:
        try:
            pdf = pdfplumber.open(path, password=password)
            _ = pdf.pages[0].width  # force decryption now rather than mid-extraction
            return pdf
        except Exception as exc:  # pdfminer raises several exception types here
            if not _is_password_error(exc):
                raise StatementError(f"{path.name}: could not open PDF ({exc})") from exc
    hint = "wrong password" if passwords else "this PDF is password-protected"
    raise PasswordRequired(f"{path.name}: {hint}. Pass --password or set FIN_PDF_PASSWORD.")


def meta_text(pdf) -> str:
    """Text above the transaction table on page 1, plus the last page (summary/closing balance)."""
    pages = [pdf.pages[0]] + ([pdf.pages[-1]] if len(pdf.pages) > 1 else [])
    out = []
    for i, page in enumerate(pages):
        text = page.extract_text() or ""
        if i == 0:
            kept = []
            for line in text.splitlines():
                low = line.lower()
                hits = sum(k in low for k in ("date", "narration", "description", "particulars",
                                              "balance", "withdrawal", "deposit", "debit", "credit"))
                if hits >= 3:
                    break
                kept.append(line)
            text = "\n".join(kept)
        else:
            text = "\n".join(line for line in text.splitlines() if "balance" in line.lower())
        out.append(text)
    return "\n".join(out)


def signature(pdf) -> str:
    """Lines on page 1 that hold nothing but a bank's name: some print it only at the foot, and the top as a picture."""
    text = pdf.pages[0].extract_text() or ""
    return "\n".join(re.findall(r"(?im)^\W*[a-z ]+ bank (?:ltd|limited)\W*$", text))


def _group_lines(words: list[dict], tol: float = 3.0) -> list[list[dict]]:
    words = sorted(words, key=lambda w: (w["top"], w["x0"]))
    lines: list[list[dict]] = []
    for w in words:
        if lines and abs(w["top"] - lines[-1][0]["top"]) <= tol:
            lines[-1].append(w)
        else:
            lines.append([w])
    for line in lines:
        line.sort(key=lambda w: w["x0"])
    return lines


def _labels(line: list[dict]) -> list[dict]:
    labels: list[dict] = []
    for w in line:
        if labels and w["x0"] - labels[-1]["x1"] < _LABEL_GAP:
            labels[-1]["text"] += " " + w["text"]
            labels[-1]["x1"] = w["x1"]
        else:
            labels.append({"text": w["text"], "x0": w["x0"], "x1": w["x1"]})
    return labels


_NUMERIC_FIELDS = {"debit", "credit", "amount", "balance", "drcr_or_amount"}
_AMOUNT_WORD = re.compile(r"^\(?-?[\d,]*\d\.\d{1,2}\)?(cr|dr)?$|^\(?(cr|dr)\.?\)?$", re.I)


def _columns(labels: list[dict]) -> list[dict]:
    return [{"x0": lb["x0"], "x1": lb["x1"], "right": classify_header(lb["text"]) in _NUMERIC_FIELDS}
            for lb in labels]


def _left_edges(labels: list[dict], rows: list[list[dict]]) -> list[float] | None:
    """Where each column starts, from the space that its title and its cells take up in all rows. The title alone
    isn't enough: HDFC centres it, so narrations start far to the left of it. None if two columns overlap."""
    spans = sorted([[lb["x0"], lb["x1"], 1] for lb in labels] + [[w["x0"], w["x1"], 0] for line in rows for w in line])
    merged: list[list] = []  # [left, right, number of titles]
    for x0, x1, titles in spans:
        if merged and x0 <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], x1)
            merged[-1][2] += titles
        else:
            merged.append([x0, x1, titles])
    if any(m[2] > 1 for m in merged):
        return None
    while len(merged) > len(labels):  # close the smallest gap, e.g. a space between two words of a narration
        gaps = [(b[0] - a[1], i) for i, (a, b) in enumerate(zip(merged, merged[1:])) if a[2] + b[2] < 2]
        _, i = min(gaps)
        merged[i:i + 2] = [[merged[i][0], merged[i + 1][1], merged[i][2] + merged[i + 1][2]]]
    return [m[0] for m in merged]


def _assign(word: dict, cols: list[dict], edges: list[float] | None = None) -> int:
    """Numbers are right-aligned under their header; text starts at its column's left edge."""
    if edges:
        return max((i for i, x in enumerate(edges) if x - 1 <= word["x0"]), default=0)
    if _AMOUNT_WORD.match(word["text"].replace("₹", "")):
        right = [(abs(word["x1"] - c["x1"]), i) for i, c in enumerate(cols) if c["right"]]
        if right and min(right)[0] <= 30:
            return min(right)[1]
    starts = [i for i, c in enumerate(cols) if not c["right"] and c["x0"] - 3 <= word["x0"]]
    if starts:
        return max(starts)
    center = (word["x0"] + word["x1"]) / 2
    return min(range(len(cols)), key=lambda i: abs((cols[i]["x0"] + cols[i]["x1"]) / 2 - center))


def _is_dated(line: list[dict]) -> bool:
    return (parse_date(" ".join(w["text"] for w in line)) is not None
            and any(_AMOUNT_WORD.match(w["text"].replace("₹", "")) for w in line))


def _letterhead(pages: list[list[list[dict]]]) -> set[tuple[int, int]]:
    """(page, line) of what stands above the table on page 1, and again at the same height on a later page."""
    seen: set[tuple[int, str]] = set()
    found = set()
    for p, lines in enumerate(pages):
        for i, line in enumerate(lines):
            if _is_dated(line):
                break
            text = re.sub(r"(?i)(page\W*(?:no)?\W*)\d+", r"\1", " ".join(w["text"] for w in line))
            where = (round(line[0]["top"]), text)
            if p == 0:
                seen.add(where)
            elif where in seen:
                found.add((p, i))
    return found


@dataclass
class _Row:
    page: int
    top: float
    cells: list[str]
    kind: str  # row: a date and an amount | text: only a piece of narration | other
    letterhead: bool = False
    above: list["_Row"] = field(default_factory=list)
    below: list["_Row"] = field(default_factory=list)

    def merged(self, narration: int, ref: int | None) -> list[str]:
        """The cells, with the pieces of narration above and below in reading order."""
        parts = [*self.above, self, *self.below]
        cells = list(self.cells)
        cells[narration] = "\n".join(p.cells[narration] for p in parts if p.cells[narration])
        if ref is not None:
            cells[ref] = "".join(p.cells[ref] for p in parts)
        return cells


_LINE_GAP = 2.5  # the lines of one narration are at most this many text heights apart


def _widest_gap(pieces: list[_Row], before: _Row | None, after: _Row) -> int:
    """How many of the pieces come before the widest gap between the two lines around them."""
    if before is None:
        return 0
    tops = [before.top, *(p.top for p in pieces), after.top]
    gaps = [round(b - a, 1) for a, b in zip(tops, tops[1:])]
    return max(range(len(gaps)), key=lambda k: (gaps[k], k))


def _attach(rows: list[_Row], height: float) -> None:
    """Give each piece of narration to its row. Most banks go on below the row; some centre the row between the pieces."""
    runs = []  # neighbouring pieces, with the lines around them on the same page and the last row before them
    last: _Row | None = None
    i = 0
    while i < len(rows):
        if rows[i].kind != "text":
            last = rows[i] if rows[i].kind == "row" else last
            i += 1
            continue
        j = i
        while j < len(rows) and rows[j].kind == "text" and rows[j].page == rows[i].page:
            j += 1
        before = rows[i - 1] if i and rows[i - 1].page == rows[i].page else None
        after = rows[j] if j < len(rows) and rows[j].page == rows[i].page and rows[j].kind == "row" else None
        runs.append((rows[i:j], before, after, last))
        i = j

    # text between the titles and the first row, or closer to the next row than to the one before
    centred = any(after and (last is None or before is last and _widest_gap(pieces, before, after) < len(pieces))
                  for pieces, before, after, last in runs)
    for pieces, before, after, last in runs:
        top_of_page = before is None or before.letterhead
        cut = len(pieces)
        if centred and after:
            cut = _widest_gap(pieces, before, after)
            after.above = pieces[cut:]
        if last is None or (centred or after is None if top_of_page else before.kind == "other"):
            continue  # nothing here goes on from the row before
        for piece in pieces[:cut]:
            above = last.below[-1] if last.below else last
            if piece.letterhead or piece.page == above.page and piece.top - above.top > _LINE_GAP * height:
                break
            last.below.append(piece)


Reader = Callable[[Any], Any]  # reads the amount in a cell: None if there is none


def _bank_amount(cell: Any) -> int | None:
    return parse_amount(cell)[0]


def _page_lines(page) -> list[list[dict]]:
    return _group_lines(page.extract_words(x_tolerance=1.5, y_tolerance=2.5, keep_blank_chars=False))


def phrases(pages) -> list[list[dict]]:
    """The lines of these pages, as pieces of text with their position (text, x0, x1)."""
    return [_labels(line) for page in pages for line in _page_lines(page)]


def _words_grid(pages, read: Reader) -> Grid:
    """Fallback for tables without ruling lines: place each word in a column by its position."""
    pages = [_page_lines(page) for page in pages]
    letterhead = _letterhead(pages)
    # the table starts at a line of column titles; the titles may come back on every page
    tables: list[tuple[list[dict] | None, list[tuple[int, bool, list[dict]]]]] = [(None, [])]
    for p, lines in enumerate(pages):
        for i, line in enumerate(lines):
            labels = _labels(line)
            if map_header([lb["text"] for lb in labels]) is not None:
                tables.append((labels, []))
            else:
                tables[-1][1].append((p, (p, i) in letterhead, line))
    grid: Grid = [[" ".join(w["text"] for w in line)] for *_, line in tables[0][1]]
    # titles that are the same on every page make one table, so its columns are measured on all rows
    groups: list[tuple[list[dict], list[tuple[int, bool, list[dict]]]]] = []
    for labels, lines in tables[1:]:
        if groups and [lb["text"] for lb in groups[-1][0]] == [lb["text"] for lb in labels]:
            groups[-1][1].extend(lines)
        else:
            groups.append((labels, list(lines)))
    for labels, lines in groups:
        grid.extend(_table(labels, lines, read))
    return grid


def _table(labels: list[dict], lines: list[tuple[int, bool, list[dict]]], read: Reader) -> Grid:
    titles = [lb["text"] for lb in labels]
    mapping = map_header(titles)
    cols = _columns(labels)
    dated = [line for *_, line in lines if _is_dated(line)]
    edges = _left_edges(labels, dated) if dated else None
    narration, ref = mapping.get("narration"), mapping.get("ref")
    text_only = {mapping.get(k) for k in ("narration", "ref", "serial", "value_date")}
    rows: list[_Row] = []
    starts: list[tuple[float, int]] = []  # where the narration begins in each row
    after: Grid = []
    for page, letterhead, line in lines:
        if after or SUMMARY.search(" ".join(w["text"] for w in line)):
            after.append([lb["text"] for lb in _labels(line)])
            continue
        cells = [""] * len(cols)
        for w in line:
            i = _assign(w, cols, edges)
            if i == narration and not cells[i]:
                starts.append((w["x0"], len(rows)))
            cells[i] = (cells[i] + " " + w["text"]).strip()
        kind = "other"
        if parse_date(cells[mapping["date"]]) and any(c["right"] and read(cell) is not None
                                                      for c, cell in zip(cols, cells)):
            kind = "row"
        elif narration is not None and cells[narration] and all(not c for i, c in enumerate(cells) if i not in text_only):
            kind = "text"
        rows.append(_Row(page, line[0]["top"], cells, kind, letterhead))
    left = sorted(x for x, _ in starts)[len(starts) // 2] if starts else 0
    for x, i in starts:
        if x - left > 1:  # a line that was cut just before a space begins with it
            rows[i].cells[narration] = " " + rows[i].cells[narration]
    heights = sorted(w["bottom"] - w["top"] for line in dated for w in line)
    if narration is not None and heights:
        _attach(rows, heights[len(heights) // 2])
    out: Grid = [titles]
    for r in rows:
        if r.kind != "text":
            out.append(r.merged(narration, ref) if narration is not None and r.kind == "row" else r.cells)
    return out + after


def candidates(pages, read: Reader = _bank_amount) -> Iterator[tuple[str, Grid]]:
    for name, settings in _TABLE_SETTINGS:
        grid: Grid = []
        for page in pages:
            for table in page.extract_tables(settings):
                grid.extend(table)
        if grid:
            yield name, grid
    yield "pdf-words", _words_grid(pages, read)
