"""範本預覽（規格 7.1）。

- Word、Excel：依 Document IR 以 HTML 重繪表格與段落，保留合併儲存格；儲存格角落顯示座標（T1-R2-C3）。
- PDF：每一頁轉成圖片，以半透明框標示每個欄位的 bbox 與編號；可切換顯示重建出的表格格線。
已偵測的填寫位置以底色標示並顯示欄位編號；型別不確定的欄位用另一種顏色。
"""
from __future__ import annotations

import base64
import html
import io
from functools import lru_cache
from typing import Iterable

from PIL import Image, ImageDraw, ImageFont

from aieip.core.config import section
from aieip.core.ir import BBox, Document, Paragraph, Table
from aieip.core.models import Location
from aieip.core.schema import Field, FormSchema

COLOR_OK = "#c8efc8"
COLOR_UNCERTAIN = "#ffd59e"
RGBA_OK = (0, 160, 0)
RGBA_UNCERTAIN = (255, 140, 0)
RGBA_GRID = (30, 90, 220)
RGBA_HIGHLIGHT = (220, 0, 0)


# ================================================================ 位置文字

def format_location(doc: Document, loc: Location) -> str:
    prefix = f"第 {loc.page + 1} 頁 " if doc.source_format == "pdf" and loc.page is not None else ""
    if loc.block is None or not (0 <= loc.block < len(doc.blocks)):
        if loc.bbox is not None:
            x0, top, x1, bottom = loc.bbox
            return f"{prefix}區域 ({x0:.0f}, {top:.0f})–({x1:.0f}, {bottom:.0f})"
        return "（未指定）"
    block = doc.blocks[loc.block]
    if isinstance(block, Table):
        s = f"{prefix}T{doc.table_number(loc.block)}-R{(loc.row or 0) + 1}-C{(loc.col or 0) + 1}"
        if block.sheet_name:
            s = f"{block.sheet_name}!{s}"
        return s
    return f"{prefix}段落 {doc.paragraph_number(loc.block)}"


def _field_marks(fields: Iterable[Field], uncertain: set[str]) -> list[tuple[Field, bool]]:
    out = []
    for f in fields:
        out.append((f, f.id in uncertain))
        for ch in f.children:
            out.append((ch, ch.id in uncertain))
    return out


# ================================================================ HTML（Word、Excel）

# 一律使用行內樣式：Streamlit 的 st.html 會淨化 HTML，<style> 區塊不一定保留
ST_ROOT = ("font-family:'Microsoft JhengHei','Noto Sans TC',sans-serif;font-size:14px;color:#222;"
           "width:max-content;min-width:100%;")
ST_TABLE = "border-collapse:collapse;margin:6px 0 16px 0;"
ST_TD = ("border:1px solid #888;padding:2px 6px 4px 6px;vertical-align:top;min-width:48px;"
         "white-space:pre-wrap;")
ST_COORD = "display:block;font-size:9px;line-height:11px;color:#999;white-space:nowrap;"
ST_BADGE = ("display:inline-block;font-size:10px;line-height:14px;background:#333;color:#fff;"
            "border-radius:3px;padding:0 3px;margin:0 2px;vertical-align:top;")
ST_PTAG = "font-size:9px;color:#999;margin-right:4px;"
ST_P = "margin:4px 0;white-space:pre-wrap;"
ST_CAP = "font-size:12px;color:#555;margin-top:8px;"


def _badge(fid: str) -> str:
    return f'<span style="{ST_BADGE}">{html.escape(fid)}</span>'


def _render_spans(text: str, spans: list[tuple[int, int, str, bool]]) -> str:
    out, pos = [], 0
    for s, e, fid, unc in sorted(spans):
        if s < pos:
            continue
        out.append(html.escape(text[pos:s]))
        color = COLOR_UNCERTAIN if unc else COLOR_OK
        out.append(f'<mark style="background:{color};padding:0 1px;">{html.escape(text[s:e]) or "&nbsp;"}</mark>{_badge(fid)}')
        pos = e
    out.append(html.escape(text[pos:]))
    return "".join(out)


def render_html(doc: Document, fields: list[Field], uncertain: set[str] = frozenset()) -> str:
    cell_marks: dict[tuple, list[tuple[str, bool]]] = {}
    span_marks: dict[tuple, list[tuple[int, int, str, bool]]] = {}
    for f, unc in _field_marks(fields, uncertain):
        loc = f.location
        if loc.block is None:
            continue
        if loc.span is not None:
            key = (loc.block, loc.row, loc.col, loc.paragraph)
            span_marks.setdefault(key, []).append((loc.span[0], loc.span[1], f.id, unc))
        else:
            cell_marks.setdefault((loc.block, loc.row, loc.col), []).append((f.id, unc))

    parts = [f'<div style="{ST_ROOT}">']
    for bi, block in enumerate(doc.blocks):
        if isinstance(block, Paragraph):
            n = doc.paragraph_number(bi)
            spans = span_marks.get((bi, None, None, None), [])
            body = _render_spans(block.text, spans)
            whole = cell_marks.get((bi, None, None), [])
            if whole:
                color = COLOR_UNCERTAIN if any(u for _, u in whole) else COLOR_OK
                body = f'<span style="background:{color}">{body}</span>' + "".join(_badge(i) for i, _ in whole)
            parts.append(f'<p style="{ST_P}"><span style="{ST_PTAG}">段落 {n}</span>{body}</p>')
            continue
        tno = doc.table_number(bi)
        cap = f"表格 T{tno}" + (f"（工作表：{html.escape(block.sheet_name)}）" if block.sheet_name else "")
        parts.append(f'<div style="{ST_CAP}">{cap}</div><table style="{ST_TABLE}">')
        origins = {(c.row, c.col): c for c in block.cells}
        for r in range(block.n_rows):
            parts.append("<tr>")
            for c in range(block.n_cols):
                cell = origins.get((r, c))
                if cell is None:
                    if block.cell_at(r, c) is None:
                        parts.append(f'<td style="{ST_TD}"></td>')      # 格線上沒有儲存格（PDF 不規則表格）
                    continue
                marks = cell_marks.get((bi, cell.row, cell.col), [])
                style = ST_TD
                if marks:
                    color = COLOR_UNCERTAIN if any(u for _, u in marks) else COLOR_OK
                    style += f"background:{color};"
                paras = []
                for pi, ptext in enumerate(cell.paragraphs):
                    paras.append(_render_spans(ptext, span_marks.get((bi, cell.row, cell.col, pi), [])))
                content = "<br>".join(paras)
                badges = "".join(_badge(i) for i, _ in marks)
                coord = f"T{tno}-R{cell.row + 1}-C{cell.col + 1}"
                parts.append(f'<td rowspan="{cell.rowspan}" colspan="{cell.colspan}" style="{style}">'
                             f'<span style="{ST_COORD}">{coord}</span>{content}{badges}</td>')
            parts.append("</tr>")
        parts.append("</table>")
    parts.append("</div>")
    return "".join(parts)


# ================================================================ PDF 頁面圖片

@lru_cache(maxsize=8)
def _base_pages(source: bytes, resolution: int) -> tuple[Image.Image, ...]:
    import pdfplumber
    images = []
    with pdfplumber.open(io.BytesIO(source)) as pdf:
        for page in pdf.pages:
            images.append(page.to_image(resolution=resolution).original.convert("RGB"))
    return tuple(images)


def _font(size: int):
    for name in ("arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def field_bbox(doc: Document, loc: Location) -> tuple[int | None, BBox | None]:
    """欄位在 PDF 頁面上的 (頁碼, bbox)；位置沒有 bbox 時改用儲存格範圍。"""
    if loc.bbox is not None:
        return loc.page, loc.bbox
    if loc.block is not None and 0 <= loc.block < len(doc.blocks):
        b = doc.blocks[loc.block]
        if isinstance(b, Table) and loc.row is not None and loc.col is not None:
            cell = b.cell_at(loc.row, loc.col)
            if cell is not None and cell.bbox is not None:
                return b.page, cell.bbox
        if isinstance(b, Paragraph) and b.bbox is not None:
            return b.page, b.bbox
    return loc.page, None


def render_pdf_pages(doc: Document, fields: list[Field], source: bytes, uncertain: set[str] = frozenset(),
                     show_grid: bool = False, highlight: tuple[int, BBox] | None = None,
                     resolution: int | None = None) -> list[Image.Image]:
    resolution = resolution or int(section("pdf").get("render_resolution", 100))
    scale = resolution / 72.0
    pages = [im.copy().convert("RGBA") for im in _base_pages(source, resolution)]
    overlays = [Image.new("RGBA", im.size, (0, 0, 0, 0)) for im in pages]
    draws = [ImageDraw.Draw(o) for o in overlays]
    font = _font(max(10, int(9 * scale)))

    def rect(pno: int, bbox: BBox, rgb, fill_alpha: int, width: int = 2):
        if pno is None or not (0 <= pno < len(pages)):
            return None
        x0, top, x1, bottom = (v * scale for v in bbox)
        if x1 - x0 < 2:
            x1 = x0 + 2
        if bottom - top < 2:
            bottom = top + 2
        draws[pno].rectangle([x0, top, x1, bottom], fill=(*rgb, fill_alpha), outline=(*rgb, 230), width=width)
        return x0, top

    if show_grid:
        for b in doc.blocks:
            if isinstance(b, Table) and b.page is not None:
                for c in b.cells:
                    if c.bbox:
                        rect(b.page, c.bbox, RGBA_GRID, 0, 1)

    for f, unc in _field_marks(fields, uncertain):
        pno, bbox = field_bbox(doc, f.location)
        if bbox is None:
            continue
        rgb = RGBA_UNCERTAIN if unc else RGBA_OK
        pos = rect(pno, bbox, rgb, 60)
        if pos:
            x, y = pos
            tw = draws[pno].textlength(f.id, font=font)
            draws[pno].rectangle([x, y - font.size - 2, x + tw + 4, y], fill=(*rgb, 220))
            draws[pno].text((x + 2, y - font.size - 2), f.id, fill=(255, 255, 255, 255), font=font)

    if highlight is not None:
        rect(highlight[0], highlight[1], RGBA_HIGHLIGHT, 50, 3)

    return [Image.alpha_composite(im, ov).convert("RGB") for im, ov in zip(pages, overlays)]


# ================================================================ 可捲動的預覽框

def scroll_box(content: str | Image.Image, height: int, zoom: int = 100) -> str:
    """把預覽內容包在可上下左右捲動的框內，避免寬表格或放大的頁面被裁掉。
    height 是最大高度：內容較短時框會縮到剛好包住內容，水平捲軸緊貼在內容下方（不會落在畫面外）。
    content 為 HTML 字串或 PDF 頁面圖片；zoom 只用於圖片（100 = 符合框寬）。"""
    if isinstance(content, Image.Image):
        buf = io.BytesIO()
        content.save(buf, format="PNG", optimize=True)
        data = base64.b64encode(buf.getvalue()).decode("ascii")
        inner = (f'<img src="data:image/png;base64,{data}" alt="範本預覽" '
                 f'style="width:{zoom}%;max-width:none;height:auto;display:block;">')
    else:
        inner = content
    return (f'<div style="max-height:{height}px;overflow:auto;border:1px solid #ddd;border-radius:6px;'
            f'padding:6px;background:#fff;">{inner}</div>')


# ================================================================ 統一入口

def render_preview(doc: Document, schema: FormSchema, source: bytes, uncertain: set[str] = frozenset(),
                   show_grid: bool = False, highlight: tuple[int, BBox] | None = None
                   ) -> str | list[Image.Image]:
    """Word、Excel 回傳 HTML 字串；PDF 回傳每頁一張圖片。"""
    if doc.source_format == "pdf":
        return render_pdf_pages(doc, schema.fields, source, uncertain, show_grid, highlight)
    return render_html(doc, schema.fields, uncertain)
