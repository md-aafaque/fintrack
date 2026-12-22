"""Turn CSV / XLS / XLSX / HTML-disguised-as-XLS files into grids of cells."""

from __future__ import annotations

import csv
import io
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .model import UnsupportedFile

Grid = list[list[Any]]


def sniff(path: Path) -> str:
    """Detect the real file type from its first bytes (banks often mislabel .xls files)."""
    head = path.read_bytes()[:2048]
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "xlsx"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "xls"
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if stripped.startswith((b"<!doctype html", b"<html", b"<table", b"<?xml", b"<meta", b"<head")) or b"<table" in head.lower():
        return "html"
    suffix = path.suffix.lower()
    if suffix in {".csv", ".txt", ".tsv"} or b"," in head or b";" in head or b"\t" in head:
        return "csv"
    raise UnsupportedFile(f"{path.name}: not a PDF, Excel or CSV statement")


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def read_csv_grid(path: Path) -> list[tuple[str, Grid]]:
    text = _decode(path.read_bytes())
    if "~|~" in text:  # HDFC's credit cards
        return [("csv", [line.split("~|~") for line in text.splitlines()])]
    sample = text[:20000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    return [("csv", rows)]


def read_xlsx_grids(path: Path) -> list[tuple[str, Grid]]:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        return [(f"xlsx:{ws.title}", [list(r) for r in ws.iter_rows(values_only=True)]) for ws in wb.worksheets]
    finally:
        wb.close()


def read_xls_grids(path: Path) -> list[tuple[str, Grid]]:
    import xlrd

    book = xlrd.open_workbook(str(path))
    out = []
    for sheet in book.sheets():
        grid: Grid = []
        for r in range(sheet.nrows):
            row = []
            for c in range(sheet.ncols):
                cell = sheet.cell(r, c)
                if cell.ctype == xlrd.XL_CELL_DATE:
                    row.append(xlrd.xldate_as_datetime(cell.value, book.datemode))
                else:
                    row.append(cell.value)
            grid.append(row)
        out.append((f"xls:{sheet.name}", grid))
    return out


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[Grid] = []
        self._stack: list[Grid] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._stack.append([])
        elif tag == "tr" and self._stack:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append("".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None and self._stack:
            self._stack[-1].append(self._row)
            self._row = None
        elif tag == "table" and self._stack:
            self.tables.append(self._stack.pop())

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def read_html_grids(path: Path) -> list[tuple[str, Grid]]:
    parser = _TableParser()
    parser.feed(_decode(path.read_bytes()))
    parser.close()
    tables = sorted(parser.tables, key=len, reverse=True)
    return [(f"html:{i}", t) for i, t in enumerate(tables) if t]


def read_tabular(path: Path, file_type: str) -> list[tuple[str, Grid]]:
    if file_type == "csv":
        return read_csv_grid(path)
    if file_type == "xlsx":
        return read_xlsx_grids(path)
    if file_type == "xls":
        return read_xls_grids(path)
    if file_type == "html":
        return read_html_grids(path)
    raise UnsupportedFile(f"{path.name}: unsupported type {file_type}")
