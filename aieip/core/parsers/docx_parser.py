"""Word（.docx）解析：依文件順序走訪 body 下的段落與表格，直接讀 XML 處理合併儲存格。"""
from __future__ import annotations

import contextlib
import contextvars
from pathlib import Path

import docx
from docx.oxml.ns import qn

from ..ir import Cell, Document, Paragraph, Table
from ..text_utils import CHECK_MARKS
from . import pdf_symbols

W_P = qn("w:p")
W_TBL = qn("w:tbl")
W_SDT = qn("w:sdt")
W_SDT_CONTENT = qn("w:sdtContent")
W_TR = qn("w:tr")
W_TC = qn("w:tc")
W_R = qn("w:r")
W_T = qn("w:t")
W_TAB = qn("w:tab")
W_BR = qn("w:br")
W_CR = qn("w:cr")
W_SYM = qn("w:sym")
W_RPR = qn("w:rPr")
W_U = qn("w:u")
W_VAL = qn("w:val")
W_RFONTS = qn("w:rFonts")
W_TCPR = qn("w:tcPr")
W_GRIDSPAN = qn("w:gridSpan")
W_VMERGE = qn("w:vMerge")
W_TRPR = qn("w:trPr")
W_GRIDBEFORE = qn("w:gridBefore")
W_TRHEIGHT = qn("w:trHeight")
W_SZ = qn("w:sz")
W_TBLGRID = qn("w:tblGrid")
W_GRIDCOL = qn("w:gridCol")
W_TXBX = qn("w:txbxContent")
W_FONT = qn("w:font")
W_CHAR = qn("w:char")
W_DEL = qn("w:del")
W_NOBREAKHYPHEN = qn("w:noBreakHyphen")
W_PPR = qn("w:pPr")
W_NUMPR = qn("w:numPr")
W_NUMID = qn("w:numId")
W_ILVL = qn("w:ilvl")

# 清單項目符號是勾選框／圓圈時（例如 numbering.xml 的 lvlText 為「□」），段落文字前面補上該符號。
# {(numId, ilvl): 符號}；由 parse_docx（或 bullet_context）在解析期間設定。
_BULLETS: contextvars.ContextVar[dict[tuple[str, str], str]] = contextvars.ContextVar("_BULLETS", default={})
_BULLET_ALIASES = {"❏": "□", "❑": "□", "◻": "□", "⬜": "□", "◯": "○"}

UNDERLINED_TAB = "____"


def parse_docx(path: Path) -> Document:
    d = docx.Document(str(path))
    with bullet_context(d):
        return _parse_body(d)


@contextlib.contextmanager
def bullet_context(d):
    """解析期間記住這份文件中「項目符號是勾選框」的清單，供 paragraph_text 補上符號。"""
    token = _BULLETS.set(_checkbox_bullets(d))
    try:
        yield
    finally:
        _BULLETS.reset(token)


def _checkbox_bullets(d) -> dict[tuple[str, str], str]:
    try:
        numbering = d.part.numbering_part.element
    except (KeyError, NotImplementedError, AttributeError):
        return {}
    abstract: dict[tuple[str, str], str] = {}
    for an in numbering.iter(qn("w:abstractNum")):
        aid = an.get(qn("w:abstractNumId"))
        for lvl in an.iter(qn("w:lvl")):
            fmt, txt = lvl.find(qn("w:numFmt")), lvl.find(qn("w:lvlText"))
            if fmt is None or fmt.get(W_VAL) != "bullet" or txt is None:
                continue
            font = None
            rpr = lvl.find(W_RPR)
            rf = rpr.find(W_RFONTS) if rpr is not None else None
            if rf is not None:
                font = rf.get(qn("w:ascii")) or rf.get(qn("w:hAnsi"))
            ch = pdf_symbols.convert_text(txt.get(W_VAL) or "", font).strip()
            ch = _BULLET_ALIASES.get(ch, ch)
            if len(ch) == 1 and ch in CHECK_MARKS:
                abstract[(aid, lvl.get(qn("w:ilvl")) or "0")] = ch
    out: dict[tuple[str, str], str] = {}
    for num in numbering.iter(qn("w:num")):
        a = num.find(qn("w:abstractNumId"))
        if a is None:
            continue
        for (aid, ilvl), ch in abstract.items():
            if aid == a.get(W_VAL):
                out[(num.get(qn("w:numId")), ilvl)] = ch
    return out


def list_prefix(p) -> str:
    """清單段落的項目符號若是勾選框／圓圈，回傳該符號（paragraph_text 會放在段落文字最前面），否則回傳空字串。"""
    bullets = _BULLETS.get()
    if not bullets:
        return ""
    ppr = p.find(W_PPR)
    numpr = ppr.find(W_NUMPR) if ppr is not None else None
    if numpr is None:
        return ""
    nid, il = numpr.find(W_NUMID), numpr.find(W_ILVL)
    key = (nid.get(W_VAL) if nid is not None else None, il.get(W_VAL) if il is not None else "0")
    return bullets.get(key, "")


def _parse_body(d) -> Document:
    body = d.element.body
    children: list[Table | Paragraph] = []
    for el in _iter_block_elements(body):
        if el.tag == W_P:
            children.append(Paragraph(text=paragraph_text(el)))      # 空白段落也保留為節點
        elif el.tag == W_TBL:
            table = parse_table(el)
            if table.n_rows == 0 or table.n_cols == 0:
                continue
            children.append(table)
    return Document(source_format="docx", children=children)


def _iter_block_elements(parent):
    """body 的直接子元素中的段落與表格；內容控制項（w:sdt）會展開。"""
    for el in parent.iterchildren():
        if el.tag in (W_P, W_TBL):
            yield el
        elif el.tag == W_SDT:
            content = el.find(W_SDT_CONTENT)
            if content is not None:
                yield from _iter_block_elements(content)


def _cell_font_size(tc) -> float | None:
    """儲存格內有文字的 run 中，明確設定的最大字級（pt）。只看 run 本身的設定，不解析樣式繼承。"""
    sizes = []
    for r in tc.iter(W_R):
        if not "".join(t.text or "" for t in r.iter(W_T)).strip():
            continue
        rpr = r.find(W_RPR)
        sz = rpr.find(W_SZ) if rpr is not None else None
        v = _int_val(sz, 0) if sz is not None else 0
        if v > 0:
            sizes.append(v / 2)                         # 半點 → pt
    return max(sizes) if sizes else None


def _run_props(r) -> tuple[bool, str | None]:
    """回傳 (是否有底線, 字型名稱)。"""
    rpr = r.find(W_RPR)
    if rpr is None:
        return False, None
    underline = False
    u = rpr.find(W_U)
    if u is not None:
        val = u.get(W_VAL)
        underline = val is not None and val != "none"
    font = None
    rf = rpr.find(W_RFONTS)
    if rf is not None:
        for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            v = rf.get(qn(attr))
            if v:
                font = v
                break
    return underline, font


def _inside(el, tag, stop) -> bool:
    p = el.getparent()
    while p is not None and p is not stop:
        if p.tag == tag:
            return True
        p = p.getparent()
    return False


def paragraph_text(p) -> str:
    """段落文字：
    - 套用底線格式的空白 → 等長的 `_`（底線格式的 tab → `____`）
    - 符號字型的方框（w:sym 或符號字型字元）→ `□` 等
    - 文字方塊（w:txbxContent）內的文字略過
    - 清單的項目符號是勾選框／圓圈時，前面補上該符號（見 list_prefix）
    """
    parts: list[str] = []
    for r in p.iter(W_R):
        if _inside(r, W_TXBX, p) or _inside(r, W_DEL, p):
            continue
        underline, font = _run_props(r)
        for child in r.iterchildren():
            tag = child.tag
            if tag == W_T:
                t = child.text or ""
                if underline and t != "" and t.strip(" 　 ") == "":
                    parts.append("_" * len(t))
                else:
                    parts.append(pdf_symbols.convert_text(t, font))
            elif tag == W_TAB:
                parts.append(UNDERLINED_TAB if underline else "\t")
            elif tag in (W_BR, W_CR):
                parts.append("\n")
            elif tag == W_SYM:
                conv = pdf_symbols.convert_sym(child.get(W_FONT), child.get(W_CHAR))
                if conv:
                    parts.append(conv)
            elif tag == W_NOBREAKHYPHEN:
                parts.append("-")
    text = "".join(parts)
    if text.strip():
        prefix = list_prefix(p)
        if prefix and not text.lstrip().startswith(prefix):
            return prefix + text
    return text


def _iter_rows(tbl):
    for el in tbl.iterchildren():
        if el.tag == W_TR:
            yield el
        elif el.tag == W_SDT:
            content = el.find(W_SDT_CONTENT)
            if content is not None:
                yield from (x for x in content.iterchildren() if x.tag == W_TR)


def _iter_cells(tr):
    for el in tr.iterchildren():
        if el.tag == W_TC:
            yield el
        elif el.tag == W_SDT:
            content = el.find(W_SDT_CONTENT)
            if content is not None:
                yield from (x for x in content.iterchildren() if x.tag == W_TC)


def _int_val(el, default: int) -> int:
    if el is None:
        return default
    try:
        return int(el.get(W_VAL))
    except (TypeError, ValueError):
        return default


def _cell_children(tc) -> list[Paragraph | Table]:
    """儲存格內的段落與巢狀表格（依文件順序）；內容控制項（w:sdt）會展開。"""
    out: list[Paragraph | Table] = []
    for el in tc.iterchildren():
        if el.tag == W_P:
            out.append(Paragraph(text=paragraph_text(el)))
        elif el.tag == W_TBL:
            t = parse_table(el)
            if t.n_rows and t.n_cols:
                out.append(t)
        elif el.tag == W_SDT:
            content = el.find(W_SDT_CONTENT)
            if content is not None:
                out.extend(_cell_children(content))
    return out or [Paragraph(text="")]


def parse_table(tbl) -> Table:
    grid_cols = 0
    grid = tbl.find(W_TBLGRID)
    if grid is not None:
        grid_cols = len(grid.findall(W_GRIDCOL))

    cells: list[Cell] = []
    # 每一欄目前「縱向合併起點」的儲存格
    vorigin: dict[int, Cell] = {}
    max_col = 0
    rows = list(_iter_rows(tbl))
    row_heights: list[float | None] = []
    for r_idx, tr in enumerate(rows):
        col = 0
        trpr = tr.find(W_TRPR)
        height = None
        if trpr is not None:
            col += _int_val(trpr.find(W_GRIDBEFORE), 0)
            h = _int_val(trpr.find(W_TRHEIGHT), 0)
            height = h / 20 if h > 0 else None          # twips → pt
        row_heights.append(height)
        for tc in _iter_cells(tr):
            tcpr = tc.find(W_TCPR)
            span = 1
            vmerge = None
            if tcpr is not None:
                span = max(1, _int_val(tcpr.find(W_GRIDSPAN), 1))
                vm = tcpr.find(W_VMERGE)
                if vm is not None:
                    vmerge = vm.get(W_VAL) or "continue"
            if vmerge == "continue" and col in vorigin:
                origin = vorigin[col]
                origin.rowspan = r_idx - origin.row + 1
            else:
                cell = Cell(row=r_idx, col=col, colspan=span, children=_cell_children(tc),
                            font_size=_cell_font_size(tc))
                cells.append(cell)
                for k in range(col, col + span):
                    vorigin.pop(k, None)
                if vmerge == "restart":
                    vorigin[col] = cell
            if vmerge is None:
                for k in range(col, col + span):
                    vorigin.pop(k, None)
            col += span
        max_col = max(max_col, col)
    n_cols = max(grid_cols, max_col)
    return Table(n_rows=len(rows), n_cols=n_cols, cells=cells, row_heights=row_heights)
