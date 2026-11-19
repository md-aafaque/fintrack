"""PDF statements: try several table-extraction strategies; the balance check picks the winner."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

from .grid import classify_header, map_header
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


def open_pdf(path: Path, password: str | None):
    import pdfplumber

    try:
        pdf = pdfplumber.open(path, password=password or "")
        _ = pdf.pages[0].width  # force decryption now rather than mid-extraction
        return pdf
    except Exception as exc:  # pdfminer raises several exception types here
        if _is_password_error(exc):
            hint = "wrong password" if password else "this PDF is password-protected"
            raise PasswordRequired(f"{path.name}: {hint}. Pass --password or set FIN_PDF_PASSWORD.") from exc
        raise StatementError(f"{path.name}: could not open PDF ({exc})") from exc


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


def _assign(word: dict, cols: list[dict]) -> int:
    """Numbers are right-aligned under their header; text starts at its column's left edge."""
    if _AMOUNT_WORD.match(word["text"].replace("₹", "")):
        right = [(abs(word["x1"] - c["x1"]), i) for i, c in enumerate(cols) if c["right"]]
        if right and min(right)[0] <= 30:
            return min(right)[1]
    starts = [i for i, c in enumerate(cols) if not c["right"] and c["x0"] - 3 <= word["x0"]]
    if starts:
        return max(starts)
    center = (word["x0"] + word["x1"]) / 2
    return min(range(len(cols)), key=lambda i: abs((cols[i]["x0"] + cols[i]["x1"]) / 2 - center))


def _words_grid(pdf) -> Grid:
    """Fallback for tables without ruling lines: place each word in a column using the
    positions of the header labels (alignment-aware)."""
    grid: Grid = []
    cols: list[dict] | None = None
    for page in pdf.pages:
        words = page.extract_words(x_tolerance=1.5, y_tolerance=2.5, keep_blank_chars=False)
        for line in _group_lines(words):
            labels = _labels(line)
            texts = [lb["text"] for lb in labels]
            if map_header(texts) is not None:
                cols = _columns(labels)
                grid.append(texts)
                continue
            if cols is None:
                grid.append([" ".join(w["text"] for w in line)])
                continue
            cells = [""] * len(cols)
            for w in line:
                idx = _assign(w, cols)
                cells[idx] = (cells[idx] + " " + w["text"]).strip()
            grid.append(cells)
    return grid


def candidates(pdf) -> Iterator[tuple[str, Grid]]:
    for name, settings in _TABLE_SETTINGS:
        grid: Grid = []
        for page in pdf.pages:
            for table in page.extract_tables(settings):
                grid.extend(table)
        if grid:
            yield name, grid
    yield "pdf-words", _words_grid(pdf)
