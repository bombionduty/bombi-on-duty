"""
Google Sheets + Drive low-level client and a generic table wrapper.

`SheetTable` gives the repository layer a tiny, consistent API over a single
worksheet:
    table.all()                       -> list[dict]  (one dict per row, by header)
    table.append(row_dict)            -> appends a row in correct column order
    table.find(col, value)            -> first matching dict (or None)
    table.find_all(col, value)        -> list of matching dicts
    table.update(col, value, changes) -> update first matching row's cells

We cache reads for a few seconds to avoid hammering the Google API (which has
quota limits). Any write invalidates that table's cache.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

import gspread
from google.oauth2.service_account import Credentials

from app.config import get_settings
from app.sheets import schema

log = logging.getLogger(__name__)

_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

_CACHE_TTL = 5.0  # seconds


def build_credentials() -> Credentials:
    settings = get_settings()
    info = settings.service_account_info()
    return Credentials.from_service_account_info(info, scopes=_SCOPES)


class SheetTable:
    def __init__(self, book: "Workbook", tab_name: str):
        self.book = book
        self.tab_name = tab_name
        self.headers = schema.HEADERS[tab_name]
        # The LIVE sheet's actual header row (row 1). This — NOT the schema list —
        # is the source of truth for column POSITIONS, because reads
        # (get_all_records) are keyed by the physical row. If a new schema column
        # was appended at the end of an existing sheet while the schema lists it in
        # the middle, ordering writes by the schema list would misalign every cell
        # after that point. Ordering by the physical row keeps writes == reads.
        self._phys: list[str] | None = None
        self._ws = None
        self._cache: list[dict] | None = None
        self._cache_at = 0.0
        self._lock = threading.RLock()

    @property
    def ws(self):
        if self._ws is None:
            try:
                self._ws = self.book.spreadsheet.worksheet(self.tab_name)
                self._ensure_headers()  # add any columns a newer schema introduced
            except gspread.WorksheetNotFound:
                # Auto-create a missing tab with its headers so new features work
                # without a manual setup_sheet run.
                log.info("Creating missing worksheet %r", self.tab_name)
                self._ws = self.book.spreadsheet.add_worksheet(
                    title=self.tab_name, rows=1000, cols=len(self.headers))
                self._ws.update(values=[self.headers], range_name="A1")
                self._ws.freeze(rows=1)
                self._phys = list(self.headers)
        return self._ws

    def _ensure_headers(self) -> None:
        """Append any schema columns the sheet doesn't have yet (at the end,
        never reordering/removing), so adding a column needs no setup_sheet run.
        Also records the sheet's PHYSICAL header order for aligned writes."""
        try:
            current = self._ws.row_values(1)
        except Exception:
            self._phys = None
            return
        missing = [h for h in self.headers if h not in current]
        if missing:
            log.info("Adding new column(s) to %r: %s", self.tab_name, missing)
            self._ws.update(values=[current + missing], range_name="A1")
            self._invalidate()
            current = current + missing
        self._phys = current

    def _order(self) -> list[str]:
        """The authoritative column order for writes: the live sheet's header row.

        NEVER falls back to the schema order while the sheet is reachable — a
        mismatch there silently corrupts every cell after an out-of-order column.
        If the physical header row isn't cached yet (or a transient error left it
        unset), re-fetch it directly here so a one-off startup hiccup can't pin us
        to the wrong order for the rest of the session."""
        if self._phys is None:
            try:
                self._phys = self.ws.row_values(1)
            except Exception:
                log.exception("Could not read header row for %r", self.tab_name)
        return self._phys or list(self.headers)

    def _invalidate(self) -> None:
        self._cache = None

    def all(self, fresh: bool = False) -> list[dict]:
        with self._lock:
            now = time.time()
            if (
                not fresh
                and self._cache is not None
                and (now - self._cache_at) < _CACHE_TTL
            ):
                return list(self._cache)
            records = self._read_records()
            # get_all_records returns dicts keyed by header.
            self._cache = [dict(r) for r in records]
            self._cache_at = now
            return list(self._cache)

    def _read_records(self) -> list[dict]:
        """Read all rows, resiliently but CHEAPLY (this runs on every uncached
        read). Read by the LIVE header row (no expected_headers, so a column add
        that got rate-limited mid-write can't make it throw). One quota retry.
        On any shape error (e.g. a duplicate header) fall back once to a plain
        values read. No header writes happen here — that's the ws property's job."""
        try:
            return self.ws.get_all_records()  # keyed by the sheet's own header row
        except gspread.exceptions.APIError:   # transient quota / 5xx — one retry
            time.sleep(0.8)
            try:
                return self.ws.get_all_records()
            except Exception:
                pass
        except Exception:                     # duplicate / blank header → fallback
            pass
        try:
            return self._read_by_values()
        except Exception as e:
            log.exception("Could not read %r: %s", self.tab_name, e)
            return []

    def _read_by_values(self) -> list[dict]:
        """Read every row as plain values and key by the live header row. Tolerates
        duplicate/extra headers (last wins) and short rows (padded with '')."""
        values = self.ws.get_all_values()
        if not values:
            return []
        header = values[0]
        out = []
        for raw in values[1:]:
            row = list(raw) + [""] * (len(header) - len(raw))
            out.append({header[i]: row[i] for i in range(len(header))})
        return out

    def find(self, col: str, value: Any) -> dict | None:
        sval = str(value)
        for row in self.all():
            if str(row.get(col, "")) == sval:
                return row
        return None

    def find_all(self, col: str, value: Any) -> list[dict]:
        sval = str(value)
        return [r for r in self.all() if str(r.get(col, "")) == sval]

    def filter(self, predicate: Callable[[dict], bool]) -> list[dict]:
        return [r for r in self.all() if predicate(r)]

    def append(self, row: dict) -> dict:
        with self._lock:
            order = self._order()  # physical column order (matches reads)
            ordered = [self._cell(row.get(h, "")) for h in order]
            self.ws.append_row(ordered, value_input_option="USER_ENTERED")
            self._invalidate()
            return row

    def append_many(self, rows: list[dict]) -> None:
        if not rows:
            return
        with self._lock:
            order = self._order()
            matrix = [[self._cell(r.get(h, "")) for h in order] for r in rows]
            self.ws.append_rows(matrix, value_input_option="USER_ENTERED")
            self._invalidate()

    def update_many(self, col: str, changes_by_key: dict[str, dict]) -> int:
        """Update many rows in ONE Sheets API call (fast).

        changes_by_key maps a key value (in column `col`) to its changes dict.
        Collapses N separate round-trips into a single update_cells call — this
        is what makes checklist submit fast instead of writing item-by-item.
        """
        if not changes_by_key:
            return 0
        with self._lock:
            order = self._order()
            keys = {str(k) for k in changes_by_key}
            records = self._read_records()  # ordered, resilient to header mismatch
            cells = []
            for idx, row in enumerate(records):
                key = str(row.get(col, ""))
                if key not in keys:
                    continue
                sheet_row = idx + 2
                for ck, cv in changes_by_key[key].items():
                    if ck not in order:
                        raise KeyError(f"{ck!r} not a column of {self.tab_name}")
                    col_idx = order.index(ck) + 1
                    cells.append(gspread.Cell(sheet_row, col_idx, self._cell(cv)))
            if cells:
                self.ws.update_cells(cells, value_input_option="USER_ENTERED")
                self._invalidate()
            return len(cells)

    def delete(self, col: str, value: Any) -> int:
        """Delete EVERY row where row[col] == value. Returns the number removed.
        Rows are removed bottom-up so earlier row indices stay valid."""
        with self._lock:
            sval = str(value)
            records = self._read_records()
            sheet_rows = [idx + 2 for idx, row in enumerate(records)
                          if str(row.get(col, "")) == sval]
            for sheet_row in sorted(sheet_rows, reverse=True):
                self.ws.delete_rows(sheet_row)
            if sheet_rows:
                self._invalidate()
            return len(sheet_rows)

    def update(self, col: str, value: Any, changes: dict) -> bool:
        """Update the FIRST row where row[col] == value. Returns True if found."""
        with self._lock:
            sval = str(value)
            records = self._read_records()  # ordered, resilient to header mismatch
            for idx, row in enumerate(records):
                if str(row.get(col, "")) == sval:
                    sheet_row = idx + 2  # +1 header, +1 to 1-based
                    self._apply_changes(sheet_row, changes)
                    self._invalidate()
                    return True
            return False

    def _apply_changes(self, sheet_row: int, changes: dict) -> None:
        order = self._order()
        cells = []
        for key, val in changes.items():
            if key not in order:
                raise KeyError(f"{key!r} not a column of {self.tab_name}")
            col_idx = order.index(key) + 1
            cells.append(gspread.Cell(sheet_row, col_idx, self._cell(val)))
        if cells:
            self.ws.update_cells(cells, value_input_option="USER_ENTERED")

    @staticmethod
    def _cell(value: Any) -> Any:
        if value is None:
            return ""
        if isinstance(value, bool):
            return "TRUE" if value else "FALSE"
        return value


class Workbook:
    """Holds the opened spreadsheet and caches SheetTable wrappers."""

    def __init__(self):
        settings = get_settings()
        self.gc = gspread.authorize(build_credentials())
        # Bound every Google Sheets call so a slow/dropped connection can NEVER
        # hang forever and freeze the whole app (connect 10s, read 30s). A timed
        # -out call raises, which the scheduler tick + request handlers already
        # catch — the app keeps serving instead of locking up on a Google hiccup.
        try:
            self.gc.set_timeout((10, 30))
        except Exception:
            pass
        self.spreadsheet = self.gc.open_by_key(settings.google_sheet_id)
        self._tables: dict[str, SheetTable] = {}

    def table(self, tab_name: str) -> SheetTable:
        if tab_name not in self._tables:
            self._tables[tab_name] = SheetTable(self, tab_name)
        return self._tables[tab_name]


# ---- module-level singleton (lazy) ----
_workbook: Workbook | None = None


def get_workbook() -> Workbook:
    global _workbook
    if _workbook is None:
        _workbook = Workbook()
    return _workbook


def table(tab_name: str) -> SheetTable:
    return get_workbook().table(tab_name)
