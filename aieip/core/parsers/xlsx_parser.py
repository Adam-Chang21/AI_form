"""Excel（.xlsx）解析：每個可見工作表轉成一個 Table。"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import openpyxl
from openpyxl.utils.cell import get_column_letter, range_boundaries

from ..ir import Cell, Document, Sheet, Table
from . import pdf_symbols


def parse_xlsx(path: Path) -> Document:
    wb_val = openpyxl.load_workbook(str(path), data_only=True)
    wb_fx = openpyxl.load_workbook(str(path), data_only=False)
    sheets: list[Sheet] = []
    warnings: list[str] = []
    for ws in wb_val.worksheets:
        if ws.sheet_state != "visible":
            continue
        ws_fx = wb_fx[ws.title]
        table = _parse_sheet(ws, ws_fx, warnings=warnings)
        if table is not None:
            sheets.append(Sheet(name=ws.title, children=[table]))
    return Document(source_format="xlsx", children=sheets, warnings=warnings)


# ---------------------------------------------------------------- 範圍

def _print_area_bounds(ws) -> tuple[int, int, int, int] | None:
    """回傳列印範圍 (min_col, min_row, max_col, max_row)；多個範圍時取聯集外框。"""
    try:
        pa = ws.print_area
    except Exception:  # pragma: no cover - 舊版 openpyxl 例外
        return None
    if not pa:
        return None
    areas = pa if isinstance(pa, (list, tuple)) else str(pa).split(",")
    bounds = []
    for a in areas:
        ref = str(a).split("!")[-1].replace("$", "").strip()
        if not ref:
            continue
        try:
            b = range_boundaries(ref)
        except ValueError:
            continue
        if None in b:
            continue
        bounds.append(b)
    if not bounds:
        return None
    return (min(b[0] for b in bounds), min(b[1] for b in bounds),
            max(b[2] for b in bounds), max(b[3] for b in bounds))


def _border_sides(cell) -> int:
    b = cell.border
    if b is None:
        return 0
    return sum(1 for side in (b.left, b.right, b.top, b.bottom) if side is not None and side.style)


def _side(cell, name: str) -> bool:
    b = cell.border
    s = getattr(b, name, None) if b is not None else None
    return s is not None and bool(s.style)


def _is_empty(ws, ws_fx, r: int, c: int) -> bool:
    v = ws.cell(row=r, column=c).value
    fx = ws_fx.cell(row=r, column=c).value if ws_fx is not None else None
    return (v is None or str(v).strip() == "") and fx in (None, "")


def _visual_merges(ws, ws_fx, merged_origin: dict, min_r: int, max_r: int, min_c: int, max_c: int
                   ) -> list[tuple[int, int, int]]:
    """框線圍成一個框、但沒有合併的連續格子（同一列）→ [(列, 起欄, 迄欄)]。
    條件：第一格有左框線、最後一格有右框線、中間的格線都沒有框線，上下框線一致，後面的格子都是空的。
    例如 smartsheet 的「SUBMITTED BY」格：B 欄寬 45、C 欄寬 3.8，B2 與 C2 之間沒有框線，畫面上是同一格。"""
    out = []
    for r in range(min_r, max_r + 1):
        c = min_c
        while c <= max_c:
            a = ws.cell(row=r, column=c)
            if (r, c) in merged_origin or not _side(a, "left") or _side(a, "right"):
                c += 1
                continue
            end = c
            while end + 1 <= max_c:
                b = ws.cell(row=r, column=end + 1)
                if ((r, end + 1) in merged_origin or _side(b, "left") or not _is_empty(ws, ws_fx, r, end + 1)
                        or _side(b, "top") != _side(a, "top") or _side(b, "bottom") != _side(a, "bottom")):
                    break
                end += 1
                if _side(b, "right"):
                    break
            if end > c and _side(ws.cell(row=r, column=end), "right"):
                out.append((r, c, end))
                c = end + 1
            else:
                c += 1
    return out


DEFAULT_COL_WIDTH = 8.43     # Excel 未設定欄寬時的預設值


def _col_width(ws, c: int) -> float:
    d = ws.column_dimensions.get(get_column_letter(c))
    if d is not None and d.width:
        return float(d.width)
    w = ws.sheet_format.defaultColWidth if ws.sheet_format is not None else None
    return float(w) if w else DEFAULT_COL_WIDTH


def _box_borders(ws, r: int, c: int, rowspan: int, colspan: int) -> str:
    """合併範圍外框有框線的邊（L、R、T、B）：該邊每一格都有框線才算。"""
    rows, cols = range(r, r + rowspan), range(c, c + colspan)
    sides = (("L", "left", [(rr, c) for rr in rows]), ("R", "right", [(rr, c + colspan - 1) for rr in rows]),
             ("T", "top", [(r, cc) for cc in cols]), ("B", "bottom", [(r + rowspan - 1, cc) for cc in cols]))
    return "".join(k for k, name, pos in sides if all(_side(ws.cell(row=rr, column=cc), name) for rr, cc in pos))


def _has_content(ws, r: int, c: int, merged_origin: dict, ws_fx=None) -> bool:
    """該格有值（含沒有快取值的公式），或是被框線包圍（四邊至少兩邊有框線）的空白格。"""
    cell = ws.cell(row=r, column=c)
    if cell.value is not None and str(cell.value).strip() != "":
        return True
    if ws_fx is not None and ws_fx.cell(row=r, column=c).value not in (None, ""):
        return True
    if _border_sides(cell) >= 2:
        return True
    origin = merged_origin.get((r, c))
    if origin is not None and origin != (r, c):
        o = ws.cell(row=origin[0], column=origin[1])
        if o.value is not None and str(o.value).strip() != "":
            return True
    return False


# ---------------------------------------------------------------- 值轉文字

_DATE_TOKEN_RE = re.compile(r'"[^"]*"|\\.|yyyy|yy|mmmm|mmm|mm|m|dddd|ddd|dd|d|hh|h|ss|s|AM/PM|am/pm|e|.',
                            re.I)


def _excel_date_format(fmt: str) -> str | None:
    """把 Excel 日期格式轉成 strftime 格式（常用情況）。"""
    if not fmt or fmt.lower() == "general":
        return None
    fmt = fmt.split(";")[0]
    fmt = re.sub(r"\[[^\]]*\]", "", fmt)  # 去除 [$-404]、[紅色] 等
    tokens = _DATE_TOKEN_RE.findall(fmt)
    out: list[str] = []
    seen_hour = False
    for i, tok in enumerate(tokens):
        low = tok.lower()
        if tok.startswith('"'):
            out.append(tok[1:-1])
        elif tok.startswith("\\"):
            out.append(tok[1:])
        elif low == "yyyy" or low == "e":
            out.append("%Y")
        elif low == "yy":
            out.append("%y")
        elif low in ("mmmm", "mmm"):
            out.append("%B" if low == "mmmm" else "%b")
        elif low in ("mm", "m"):
            # 分鐘：前面出現過小時，或後面接秒
            nxt = "".join(tokens[i + 1:i + 3]).lower()
            if seen_hour or nxt.startswith(":s") or nxt.startswith("s"):
                out.append("%M")
            else:
                out.append("%m" if low == "mm" else "%-m")
        elif low in ("dddd", "ddd"):
            out.append("%A" if low == "dddd" else "%a")
        elif low in ("dd", "d"):
            out.append("%d" if low == "dd" else "%-d")
        elif low in ("hh", "h"):
            seen_hour = True
            out.append("%H")
        elif low in ("ss", "s"):
            out.append("%S")
        elif low == "am/pm":
            out.append("%p")
        else:
            out.append(tok.replace("%", "%%"))
    return "".join(out)


def _strftime(value: dt.datetime | dt.date | dt.time, fmt: str) -> str:
    # %-m / %-d（不補零）在 Windows 不支援，自行處理
    def repl(m: re.Match) -> str:
        code = m.group(1)
        if code == "m":
            return str(value.month)
        return str(value.day)
    fmt2 = re.sub(r"%-([md])", repl, fmt)
    return value.strftime(fmt2)


def cell_value_text(value, number_format: str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        pyfmt = _excel_date_format(number_format or "")
        if pyfmt:
            try:
                return _strftime(value, pyfmt)
            except (ValueError, AttributeError):
                pass
        if isinstance(value, dt.datetime):
            return value.strftime("%Y/%m/%d %H:%M") if (value.hour or value.minute) else value.strftime("%Y/%m/%d")
        if isinstance(value, dt.date):
            return value.strftime("%Y/%m/%d")
        return value.strftime("%H:%M")
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return str(value)


# ---------------------------------------------------------------- 工作表

VISUAL_MERGE = True


def _parse_sheet(ws, ws_fx, warnings: list[str]) -> Table | None:
    merged: dict[tuple[int, int], tuple[int, int, int, int]] = {}   # 左上角 → (min_col, min_row, max_col, max_row)
    merged_origin: dict[tuple[int, int], tuple[int, int]] = {}
    for rng in ws.merged_cells.ranges:
        mc, mr, xc, xr = rng.min_col, rng.min_row, rng.max_col, rng.max_row
        merged[(mr, mc)] = (mc, mr, xc, xr)
        for r in range(mr, xr + 1):
            for c in range(mc, xc + 1):
                merged_origin[(r, c)] = (mr, mc)

    area = _print_area_bounds(ws)
    if area:
        min_c, min_r, max_c, max_r = area
    else:
        min_c, min_r, max_c, max_r = ws.min_column, ws.min_row, ws.max_column, ws.max_row
        # 去除四周完全空白的列與欄（保留被框線包圍的空白格）
        def row_used(r):
            return any(_has_content(ws, r, c, merged_origin, ws_fx) for c in range(min_c, max_c + 1))

        def col_used(c, r0, r1):
            return any(_has_content(ws, r, c, merged_origin, ws_fx) for r in range(r0, r1 + 1))

        while min_r <= max_r and not row_used(min_r):
            min_r += 1
        while max_r >= min_r and not row_used(max_r):
            max_r -= 1
        if min_r > max_r:
            return None
        while min_c <= max_c and not col_used(min_c, min_r, max_r):
            min_c += 1
        while max_c >= min_c and not col_used(max_c, min_r, max_r):
            max_c -= 1
        if min_c > max_c:
            return None

    if VISUAL_MERGE:
        for r, c0, c1 in _visual_merges(ws, ws_fx, merged_origin, min_r, max_r, min_c, max_c):
            merged[(r, c0)] = (c0, r, c1, r)
            for c in range(c0, c1 + 1):
                merged_origin[(r, c)] = (r, c0)

    cells: list[Cell] = []
    for r in range(min_r, max_r + 1):
        for c in range(min_c, max_c + 1):
            origin = merged_origin.get((r, c))
            rowspan = colspan = 1
            if origin is not None:
                if origin != (r, c):
                    # 合併區域的延伸格：若左上角在範圍外（被列印範圍截斷），把第一個可見格當作起點
                    o_r, o_c = origin
                    if o_r >= min_r and o_c >= min_c:
                        continue
                    if (r != max(o_r, min_r)) or (c != max(o_c, min_c)):
                        continue
                mc, mr, xc, xr = merged[origin]
                rowspan = min(xr, max_r) - r + 1
                colspan = min(xc, max_c) - c + 1
                src = ws.cell(row=origin[0], column=origin[1])
                src_fx = ws_fx.cell(row=origin[0], column=origin[1])
            else:
                src = ws.cell(row=r, column=c)
                src_fx = ws_fx.cell(row=r, column=c)
            text = cell_value_text(src.value, src.number_format)
            if src.value is None and isinstance(src_fx.value, str) and src_fx.value.startswith("="):
                text = src_fx.value
                warnings.append(
                    f"工作表「{ws.title}」{get_column_letter(src.column)}{src.row} 的公式沒有快取值，保留公式字串"
                )
            font = src.font.name if src.font is not None else None
            if text and pdf_symbols.is_symbol_font(font):
                text = pdf_symbols.convert_text(text, font)
            if text and src.font is not None and src.font.underline and text.strip(" 　") == "":
                text = "_" * len(text)
            text = text.replace("\r\n", "\n").replace("\r", "\n")
            cells.append(Cell(row=r - min_r, col=c - min_c, rowspan=rowspan, colspan=colspan,
                              text=text, width=sum(_col_width(ws, k) for k in range(c, c + colspan)),
                              borders=_box_borders(ws, r, c, rowspan, colspan)))
    return Table(n_rows=max_r - min_r + 1, n_cols=max_c - min_c + 1,
                 cells=cells, sheet_name=ws.title)
