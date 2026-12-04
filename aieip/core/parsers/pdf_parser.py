"""PDF 解析：前置檢查、文字整理、表格重建、繪製底線、符號字元。

本版依「由 Microsoft Word、Excel 匯出的 PDF」的特性設計（規格 4.4.0）。
主要邏輯集中在 `build_document()`，輸入為 pdfplumber 的字元／線段／矩形字典，
因此單元測試可以直接以程式組合資料，不必產生實際 PDF。
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ..config import section
from ..ir import BBox, BlankSpan, Cell, Document, Page, Paragraph, Table
from ..text_utils import is_pua
from . import pdf_geometry, pdf_symbols
from .errors import ParseError

MSG_SCANNED = "此 PDF 為掃描檔，目前不支援"
MSG_GARBLED = "此 PDF 的文字無法正確讀出，建議改上傳原始 Word / Excel 檔"
MSG_ACROFORM = "此 PDF 含正式表單欄位；本版仍以啟發式偵測為主"


@dataclass
class PageData:
    """一頁的原始資料（pdfplumber 物件字典）。"""
    width: float
    height: float
    chars: list[dict] = field(default_factory=list)
    lines: list[dict] = field(default_factory=list)
    rects: list[dict] = field(default_factory=list)
    curves: list[dict] = field(default_factory=list)
    has_images: bool = False
    rotation: int = 0


@dataclass
class Line:
    """依座標重組的一行文字。"""
    chars: list[dict]
    text: str
    char_x: list[tuple[float, float]]
    bbox: BBox

    @property
    def height(self) -> float:
        return self.bbox[3] - self.bbox[1]


def _cfg(cfg: dict | None) -> dict:
    base = section("pdf")
    if cfg:
        base = {**base, **cfg}
    return base


# ================================================================ 讀檔

def parse_pdf(path: Path, cfg: dict | None = None) -> Document:
    import pdfplumber

    cfg = _cfg(cfg)
    pages: list[PageData] = []
    try:
        pdf = pdfplumber.open(str(path))
    except Exception as e:  # pdfminer 對壞檔會丟出各種例外
        raise ParseError(f"無法開啟 PDF：{e}") from e
    with pdf:
        creator = " ".join(str((pdf.metadata or {}).get(k, "")) for k in ("Creator", "Producer"))
        for page in pdf.pages:
            p = page.dedupe_chars()
            pages.append(PageData(
                width=float(page.width), height=float(page.height),
                chars=list(p.chars), lines=list(page.lines), rects=list(page.rects),
                curves=list(page.curves), has_images=bool(page.images),
                rotation=int(page.rotation or 0),
            ))
    precheck(pages, cfg)
    warnings: list[str] = []
    if has_acroform(path):
        warnings.append(MSG_ACROFORM)
    return build_document(pages, cfg, creator=creator, warnings=warnings)


def has_acroform(path: Path) -> bool:
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        fields = reader.get_fields()
        return bool(fields)
    except Exception:
        return False


# ================================================================ 4.4.1 前置檢查

def precheck(pages: list[PageData], cfg: dict | None = None) -> None:
    """掃描檔與亂碼檢查；不通過時丟出 ParseError。"""
    cfg = _cfg(cfg)
    chars = [c for p in pages for c in p.chars if c.get("text", "").strip()]
    if len(chars) < cfg["scan_min_chars"] and any(p.has_images for p in pages):
        raise ParseError(MSG_SCANNED)
    if not chars:
        return
    bad = 0
    for c in chars:
        t = c["text"]
        if "(cid:" in t:
            bad += 1
        elif any(is_pua(ch) for ch in t) and not all(
                pdf_symbols.is_known_symbol(ch, c.get("fontname")) for ch in t if is_pua(ch)):
            bad += 1
    if bad / len(chars) > cfg["garbled_ratio"]:
        raise ParseError(MSG_GARBLED)


# ================================================================ 文字整理

def prepare_chars(raw: list[dict]) -> list[dict]:
    """只保留水平文字；符號字型字元轉換；去除空白字元（空白改由字距推算）。"""
    out = []
    for c in raw:
        if not c.get("upright", True):
            continue                       # 浮水印、旋轉文字
        m = c.get("matrix")
        if m and (abs(m[1]) > 1e-3 or abs(m[2]) > 1e-3):
            continue
        text = c.get("text", "")
        font = c.get("fontname", "")
        if pdf_symbols.is_symbol_font(font):
            text = pdf_symbols.convert_text(text, font)
        if text.strip() == "":
            continue
        out.append({"text": text, "x0": float(c["x0"]), "x1": float(c["x1"]),
                    "top": float(c["top"]), "bottom": float(c["bottom"]),
                    "fontname": font})
    return out


def _cy(c: dict) -> float:
    return (c["top"] + c["bottom"]) / 2


def group_lines(chars: list[dict], cfg: dict | None = None) -> list[Line]:
    """依 y 座標分組成行（垂直位置差 < 字高的一半），每行再依 x 座標排序。"""
    cfg = _cfg(cfg)
    groups: list[dict] = []
    for c in sorted(chars, key=lambda c: (_cy(c), c["x0"])):
        h = max(c["bottom"] - c["top"], 1.0)
        cy = _cy(c)
        target = None
        for g in reversed(groups[-4:]):
            if abs(cy - g["cy"]) < 0.5 * min(h, g["h"]):
                target = g
                break
        if target is None:
            groups.append({"cy": cy, "h": h, "chars": [c]})
        else:
            target["chars"].append(c)
    lines = [_make_line(sorted(g["chars"], key=lambda c: c["x0"]), cfg) for g in groups]
    return sorted(lines, key=lambda ln: ((ln.bbox[1] + ln.bbox[3]) / 2, ln.bbox[0]))


def _make_line(chars: list[dict], cfg: dict) -> Line:
    ratio = cfg.get("gap_space_ratio", 0.5)
    text: list[str] = []
    xs: list[tuple[float, float]] = []
    prev = None
    for c in chars:
        if prev is not None:
            gap = c["x0"] - prev["x1"]
            size = max(prev["bottom"] - prev["top"], c["bottom"] - c["top"], 1.0)
            if gap > 0.15 * size:
                n = max(1, round(gap / (ratio * size)))
                for _ in range(n):
                    text.append(" ")
                    xs.append((prev["x1"], c["x0"]))
        t = c["text"]
        w = (c["x1"] - c["x0"]) / max(len(t), 1)
        for k, ch in enumerate(t):
            text.append(ch)
            xs.append((c["x0"] + k * w, c["x0"] + (k + 1) * w))
        prev = c
    bbox = (min(c["x0"] for c in chars), min(c["top"] for c in chars),
            max(c["x1"] for c in chars), max(c["bottom"] for c in chars))
    return Line(chars=chars, text="".join(text), char_x=xs, bbox=bbox)


# ================================================================ 4.4.6 頁首頁尾

def remove_headers_footers(pages_chars: list[list[dict]], heights: list[float],
                           cfg: dict | None = None) -> list[list[dict]]:
    """同一位置（頁面上緣／下緣）在多數頁面重複出現的文字視為頁首頁尾，予以移除。頁碼數字視為相同。"""
    cfg = _cfg(cfg)
    n = len(pages_chars)
    if n < 2:
        return pages_chars
    margin = cfg["header_footer_margin"]
    per_page: list[list[tuple[str, Line]]] = []
    counter: Counter[str] = Counter()
    for chars, h in zip(pages_chars, heights):
        marks = []
        for ln in group_lines(chars, cfg):
            zone = "top" if ln.bbox[1] < margin else ("bottom" if ln.bbox[3] > h - margin else None)
            if zone is None:
                continue
            key = zone + ":" + re.sub(r"\d+", "#", ln.text.replace(" ", ""))
            marks.append((key, ln))
        per_page.append(marks)
        counter.update({k for k, _ in marks})
    threshold = max(2, math.ceil(cfg["header_footer_ratio"] * n))
    out = []
    for chars, marks in zip(pages_chars, per_page):
        drop = {id(c) for key, ln in marks if counter[key] >= threshold for c in ln.chars}
        out.append([c for c in chars if id(c) not in drop])
    return out


# ================================================================ 組裝

def _inside(c: dict, bbox: BBox) -> bool:
    x, y = (c["x0"] + c["x1"]) / 2, _cy(c)
    return bbox[0] <= x <= bbox[2] and bbox[1] <= y <= bbox[3]


def _row0_text(t: Table) -> str:
    return "|".join(c.text.replace("\n", "").replace(" ", "") for c in t.row_cells(0))


def build_document(pages: list[PageData], cfg: dict | None = None, creator: str = "",
                   warnings: list[str] | None = None) -> Document:
    cfg = _cfg(cfg)
    warnings = list(warnings or [])
    pages_chars = [prepare_chars(p.chars) for p in pages]
    pages_chars = remove_headers_footers(pages_chars, [p.height for p in pages], cfg)
    from_excel = "excel" in creator.lower()

    items: list[tuple[tuple, Table | Paragraph]] = []
    prev_tables: list[Table] = []
    for pno, (page, chars) in enumerate(zip(pages, pages_chars)):
        tables, paragraphs = build_page(pno, page, chars, cfg)
        # 4.4.3-6：跨頁重複表頭
        if tables and prev_tables:
            first, last = tables[0], prev_tables[-1]
            r0 = _row0_text(first)
            if r0.strip("|") and r0 == _row0_text(last):
                first.repeated_header = True
        prev_tables = tables
        # 大範圍無框線區域提醒
        if paragraphs:
            top = min(p.bbox[1] for p in paragraphs)
            bottom = max(p.bbox[3] for p in paragraphs)
            if (len(paragraphs) >= cfg["borderless_min_lines"]
                    and (bottom - top) >= cfg["borderless_min_height"] * page.height
                    and (from_excel or not tables)):
                warnings.append(
                    f"第 {pno + 1} 頁有大範圍沒有框線的區域，可能有欄位未被偵測；若有原始 Word / Excel 檔，建議上傳原始檔"
                )
        for t in tables:
            items.append(((pno, t.bbox[1], t.bbox[0]), t))
        for p in paragraphs:
            items.append(((pno, p.bbox[1], p.bbox[0]), p))
        if page.rotation:
            warnings.append(f"第 {pno + 1} 頁旋轉 {page.rotation} 度，已依旋轉後的方向處理")

    items.sort(key=lambda it: it[0])
    page_nodes = [Page(number=pno, children=[b for k, b in items if k[0] == pno]) for pno in range(len(pages))]
    return Document(source_format="pdf", children=page_nodes, warnings=warnings,
                    page_sizes=[(p.width, p.height) for p in pages])


def build_page(pno: int, page: PageData, chars: list[dict], cfg: dict | None = None
               ) -> tuple[list[Table], list[Paragraph]]:
    """單頁：線條整理 → 表格重建 → 文字分配 → 表格外段落 → 繪製底線。"""
    cfg = _cfg(cfg)
    geom = pdf_geometry.collect_segments(page.lines, page.rects, page.curves, cfg)
    grids, free_h, _ = pdf_geometry.find_tables(geom, cfg)

    # 繪製的小正方形 → 在其位置插入一個 □
    chars = list(chars) + [{"text": "□", "x0": b[0], "x1": b[2], "top": b[1], "bottom": b[3]}
                           for b in geom.checkboxes]

    # 文字分配到儲存格
    cell_chars: dict[tuple[int, int], list[dict]] = {}
    outside: list[dict] = []
    for c in chars:
        placed = False
        for ti, g in enumerate(grids):
            if not _inside(c, g.bbox):
                continue
            for ci, gc in enumerate(g.cells):
                if _inside(c, gc.bbox):
                    cell_chars.setdefault((ti, ci), []).append(c)
                    placed = True
                    break
            if placed:
                break
        if not placed:
            outside.append(c)

    tables: list[Table] = []
    for ti, g in enumerate(grids):
        cells = []
        for ci, gc in enumerate(g.cells):
            lines = group_lines(cell_chars.get((ti, ci), []), cfg)
            paras = [ln.text for ln in lines] or [""]
            cells.append(Cell(row=gc.row, col=gc.col, rowspan=gc.rowspan, colspan=gc.colspan,
                              text="\n".join(paras), paragraphs=paras, bbox=gc.bbox))
        tables.append(Table(n_rows=g.n_rows, n_cols=g.n_cols, cells=cells,
                            page=pno, bbox=g.bbox))

    lines = group_lines(outside, cfg)
    spans = assign_blank_spans(lines, free_h, [g.bbox for g in grids], cfg)
    paragraphs = [Paragraph(text=ln.text, page=pno, bbox=ln.bbox,
                            blank_spans=spans.get(i, []), char_x=ln.char_x)
                  for i, ln in enumerate(lines)]
    return tables, paragraphs


# ================================================================ 4.4.4 繪製的底線

def _in_any(seg: pdf_geometry.Segment, boxes: list[BBox]) -> bool:
    mx = (seg.start + seg.end) / 2
    return any(b[0] <= mx <= b[2] and b[1] - 1 <= seg.pos <= b[3] + 1 for b in boxes)


def assign_blank_spans(lines: list[Line], free_h: list[pdf_geometry.Segment], table_boxes: list[BBox],
                       cfg: dict | None = None) -> dict[int, list[BlankSpan]]:
    """不屬於表格、長度 ≥ underline_min_len 的水平線，若位於某行文字基線附近且上方沒有文字，
    記錄為該行的 BlankSpan。涵蓋 Word「底線格式」的空白與 Excel 的單獨下框線。"""
    cfg = _cfg(cfg)
    result: dict[int, list[BlankSpan]] = {}
    for seg in free_h:
        if seg.length < cfg["underline_min_len"] or _in_any(seg, table_boxes):
            continue
        best, best_d = None, None
        for i, ln in enumerate(lines):
            h = max(ln.height, 1.0)
            if not (ln.bbox[3] - 0.5 * h <= seg.pos <= ln.bbox[3] + h):
                continue
            # 水平方向需與該行相鄰：線在文字右側不遠處、與文字重疊，或文字緊接在線的右側
            if seg.start - ln.bbox[2] > 200 or ln.bbox[0] - seg.end > 3 * h:
                continue
            # 線的上方有文字 → 這是文字底線（例如標題加底線），不是填寫區
            above = False
            for c in ln.chars:
                ov = min(c["x1"], seg.end) - max(c["x0"], seg.start)
                if ov > 0.5 * (c["x1"] - c["x0"]):
                    above = True
                    break
            if above:
                continue
            d = abs(seg.pos - ln.bbox[3])
            if best_d is None or d < best_d:
                best, best_d = i, d
        if best is None:
            continue
        ln = lines[best]
        offset = len(ln.text)
        for k, (x0, _x1) in enumerate(ln.char_x):
            if x0 >= seg.start - 1 and ln.text[k] != " ":
                offset = k
                break
        result.setdefault(best, []).append(
            BlankSpan(char_offset=offset, bbox=(seg.start, ln.bbox[1], seg.end, seg.pos)))
    for spans in result.values():
        spans.sort(key=lambda s: (s.char_offset, s.bbox[0]))
    return result
