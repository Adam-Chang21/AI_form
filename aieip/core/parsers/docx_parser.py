"""Word（.docx）解析：依文件順序走訪 body 下的段落與表格，直接讀 XML 處理合併儲存格。"""
from __future__ import annotations

from pathlib import Path

import docx
from docx.oxml.ns import qn

from ..ir import Cell, Document, Paragraph, Table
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
W_TBLGRID = qn("w:tblGrid")
W_GRIDCOL = qn("w:gridCol")
W_TXBX = qn("w:txbxContent")
W_FONT = qn("w:font")
W_CHAR = qn("w:char")
W_DEL = qn("w:del")
W_NOBREAKHYPHEN = qn("w:noBreakHyphen")

UNDERLINED_TAB = "____"


def parse_docx(path: Path) -> Document:
    d = docx.Document(str(path))
    body = d.element.body
    blocks: list[Table | Paragraph] = []
    warnings: list[str] = []
    for el in _iter_block_elements(body):
        if el.tag == W_P:
            text = paragraph_text(el)
            if text.strip() == "":
                continue
            blocks.append(Paragraph(index=len(blocks), text=text))
        elif el.tag == W_TBL:
            table = parse_table(el, index=len(blocks))
            if table.n_rows == 0 or table.n_cols == 0:
                continue
            blocks.append(table)
            tno = sum(isinstance(b, Table) for b in blocks)
            for c in table.cells:
                if c.nested:
                    warnings.append(f"T{tno}-R{c.row + 1}-C{c.col + 1} 含巢狀表格，內層文字已併入，請人工確認")
    return Document(source_format="docx", blocks=blocks, warnings=warnings)


def _iter_block_elements(parent):
    """body 的直接子元素中的段落與表格；內容控制項（w:sdt）會展開。"""
    for el in parent.iterchildren():
        if el.tag in (W_P, W_TBL):
            yield el
        elif el.tag == W_SDT:
            content = el.find(W_SDT_CONTENT)
            if content is not None:
                yield from _iter_block_elements(content)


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
    return "".join(parts)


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


def _cell_paragraphs(tc) -> tuple[list[str], bool]:
    """儲存格內的段落文字；巢狀表格的文字併入（逐列以空白分隔各格）。"""
    paras: list[str] = []
    nested = False
    for el in tc.iterchildren():
        if el.tag == W_P:
            paras.append(paragraph_text(el))
        elif el.tag == W_TBL:
            nested = True
            for tr in _iter_rows(el):
                row_texts = []
                for inner_tc in _iter_cells(tr):
                    inner, _ = _cell_paragraphs(inner_tc)
                    row_texts.append(" ".join(t for t in inner if t.strip()))
                paras.append(" ".join(t for t in row_texts if t))
        elif el.tag == W_SDT:
            content = el.find(W_SDT_CONTENT)
            if content is not None:
                for sub in content.iterchildren():
                    if sub.tag == W_P:
                        paras.append(paragraph_text(sub))
    # 去除尾端的空段落（Word 儲存格最後常有空段落），但至少保留一段
    while len(paras) > 1 and paras[-1].strip() == "":
        paras.pop()
    return paras or [""], nested


def parse_table(tbl, index: int) -> Table:
    grid_cols = 0
    grid = tbl.find(W_TBLGRID)
    if grid is not None:
        grid_cols = len(grid.findall(W_GRIDCOL))

    cells: list[Cell] = []
    # 每一欄目前「縱向合併起點」的儲存格
    vorigin: dict[int, Cell] = {}
    max_col = 0
    rows = list(_iter_rows(tbl))
    for r_idx, tr in enumerate(rows):
        col = 0
        trpr = tr.find(W_TRPR)
        if trpr is not None:
            col += _int_val(trpr.find(W_GRIDBEFORE), 0)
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
                paras, nested = _cell_paragraphs(tc)
                cell = Cell(row=r_idx, col=col, colspan=span, text="\n".join(paras),
                            paragraphs=paras, nested=nested)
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
    return Table(index=index, n_rows=len(rows), n_cols=n_cols, cells=cells)
