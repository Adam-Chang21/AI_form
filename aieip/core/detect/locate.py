"""手動新增欄位（規則漏偵測）的位置：依標籤在範本上找到原文，再推算填寫位置。

手動新增的欄位一定是範本上印著、但規則沒認出來的欄位，所以標籤就是範本上的原文，不需要使用者另外指定位置。
找法：把標籤（忽略空白與結尾冒號）在每個段落、每個儲存格的段落中搜尋，每個出現的地方推算一個填寫位置：
- 整格只有標籤：右邊的空白格 → 下方的空白格 → 標籤格本身（標籤與填寫區同格）。
  選擇題／勾選框：右邊或下方那一格有勾選框（□A □B）時用那一段；沒有時用標籤格本身（每個選項各一格，取值時往右找）。
- 標籤在一段文字中：
  - 選擇題：標籤之後到段落結尾（選項的勾選框在這一段）。
  - 勾選框：標籤前後幾個字（勾選框在標籤旁邊）。
  - 其他：冒號之後的底線或空白；後面沒有任何字時是提示句，位置是段落結尾（長度 0 的區段，取值時連同後面的段落一起取）。
同一段文字出現好幾次時全部列出，和上層節點在同一個表格的排前面，由使用者在畫面上選。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..ir import Cell, Document, Paragraph, Table
from ..models import Location
from ..text_utils import BLANK_CHARS, CHECK_MARKS, clean_label, normalize_marks

_COLON = re.compile(r"[ \t　]*[:：]?")
_BLANK_RUN = re.compile(r"[ \t　_＿．.…‥·]*")


@dataclass
class Hit:
    location: Location
    context: str            # 給使用者看的上下文（範本上的原文）
    top: str                # 所在的頂層區塊路徑（T1、P3），用來和上層節點比對


def _core(text: str) -> str:
    """比對用：去掉空白與結尾冒號。"""
    return re.sub(r"\s+", "", clean_label(text)).rstrip(":：")


def _is_blank(cell: Cell | None) -> bool:
    return cell is not None and not cell.text.strip(BLANK_CHARS)


def _snippet(text: str, s: int, e: int) -> str:
    a, b = max(0, s - 12), min(len(text), e + 20)
    out = re.sub(r"\s+", " ", text[a:b]).strip()
    return ("…" if a > 0 else "") + out + ("…" if b < len(text) else "")


def _box_paragraph(t: Table, cell: Cell) -> Location | None:
    """選擇題的標籤自成一格時，選項（□A □B）在右邊或下方那一格：回傳有勾選框的那一段（整段）。"""
    for c in (t.right_of(cell), t.below(cell)):
        if c is None:
            continue
        for i, p in enumerate(c.paragraphs or [c.text]):
            if any(ch in CHECK_MARKS for ch in normalize_marks(p)):
                node = c.paragraph_path(i) if c.paragraphs else c.path
                return Location(node=node, span=(0, len(p)), page=t.page, bbox=c.bbox)
    return None


def _cell_target(t: Table, cell: Cell, ftype: str) -> Cell:
    if ftype in ("choice", "checkbox"):
        return cell                 # 勾選格在儲存格（每個選項一格）：取值時從標籤格往右找
    right, below = t.right_of(cell), t.below(cell)
    for c in (right, below):
        if _is_blank(c):
            return c
    return cell                     # 旁邊都不是空白格：標籤與填寫區在同一格（「申請人：」後面留白）


def _inline_span(text: str, s: int, e: int, ftype: str) -> tuple[int, int]:
    if ftype == "choice":
        return s, len(text)
    if ftype == "checkbox":
        return max(0, s - 3), min(len(text), e + 3)
    p = e + _COLON.match(text, e).end() - e
    q = _BLANK_RUN.match(text, p).end()
    if q == len(text) and not text[p:q].strip(" \t　"):      # 後面沒有底線：提示句，填寫區在段落結尾之後
        return len(text), len(text)
    return p, q


def _units(doc: Document):
    """(路徑, 文字, 所在儲存格, 所在表格, 段落物件)：頂層段落，以及每個儲存格（含巢狀表格）裡的每一段。"""
    for b in doc.blocks:
        if isinstance(b, Paragraph):
            yield b.path, b.text, None, None, b
    for t in doc.tables():
        for cell in t.cells:
            for i, p in enumerate(cell.paragraphs or [cell.text]):
                path = cell.paragraph_path(i) if cell.paragraphs else cell.path
                yield path, p, cell, t, None
            if len(cell.paragraphs) > 1:            # 標籤跨好幾段（「國籍*」「Nationality」）：整格再找一次
                yield cell.path, cell.text, cell, t, None


def locate_label(doc: Document, label: str, ftype: str = "text", near: str | None = None) -> list[Hit]:
    """標籤在範本上出現的每個地方，各推算一個填寫位置。near：上層節點的位置（同一個表格的排前面）。"""
    core = _core(label)
    if not core:
        return []
    pat = re.compile(r"\s*".join(re.escape(ch) for ch in core))
    w = doc.where(near) if near else None
    near_cell, near_t = (w.cell, w.table) if w is not None else (None, None)
    hits: list[Hit] = []
    seen: set[tuple] = set()
    for path, text, cell, t, para in _units(doc):
        for m in pat.finditer(text):
            s, e = m.span()
            if cell is not None and t is not None and _core(cell.text) == core:     # 整格只有標籤
                target = _cell_target(t, cell, ftype)
                # 二維表格：標籤是欄標題、上層是同一個表格下方某一列的列標籤 → 該列、該欄的格子
                if near_cell is not None and near_t is t and near_cell.row > cell.row:
                    target = t.cell_at(near_cell.row, cell.col) or target
                loc = Location(node=target.path, page=t.page, bbox=target.bbox)
                if ftype in ("choice", "checkbox"):
                    loc = _box_paragraph(t, cell) or loc
                row = " ".join(c.text for c in t.row_cells(cell.row))
                context = _snippet(row, 0, min(len(row), 20))           # 整列的文字（標籤與旁邊的格子）
            else:
                span = _inline_span(text, s, e, ftype)
                page, bbox = (t.page, cell.bbox) if cell is not None else (para.page, para.bbox)
                loc = Location(node=path, span=span, page=page, bbox=bbox)
                context = _snippet(text, s, e)
            key = (loc.node, loc.span)
            if key in seen:
                continue
            seen.add(key)
            hits.append(Hit(loc, context, path.split("/")[0]))
    top = near.split("/")[0] if near else None
    hits.sort(key=lambda h: (h.top != top, doc.order_key(h.location.node)))   # 和上層同一個表格的在前，其餘依文件順序
    return hits
