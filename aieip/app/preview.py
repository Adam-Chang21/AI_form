"""範本預覽（規格 7.1）。

- Word、Excel：依文件樹以 HTML 重繪表格（含巢狀表格）與段落，保留合併儲存格；儲存格角落顯示路徑（T1/R2/C3）。
- PDF：每一頁轉成圖片，以半透明框標示每個欄位的 bbox 與標籤；可切換顯示重建出的表格格線。
已偵測的填寫位置以底色標示並顯示欄位標籤；型別不確定的欄位用另一種顏色。
滑鼠移到欄位上時，欄位樹上對應的節點會加上紅框；點一下就選取該節點（HOVER_JS）。
"""
from __future__ import annotations

import base64
import html
import io
from functools import lru_cache
from typing import Iterable

from PIL import Image, ImageDraw, ImageFont

from aieip.core.config import section
from aieip.core.ir import BBox, Cell, Document, Paragraph, Table, describe_path
from aieip.core.models import Location
from aieip.core.schema import Field, FormSchema, walk

COLOR_OK = "#c8efc8"
COLOR_UNCERTAIN = "#ffd59e"
RGBA_OK = (0, 160, 0)
RGBA_UNCERTAIN = (255, 140, 0)
RGBA_GRID = (30, 90, 220)
RGBA_HIGHLIGHT = (220, 0, 0)


def _field_marks(fields: Iterable[Field], uncertain: set[str]) -> list[tuple[Field, bool]]:
    """要標示的節點：有位置的欄位（群組不標示）。"""
    return [(f, f.id in uncertain) for f, _ in walk(list(fields)) if not f.is_group and f.location is not None]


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


def _node_attr(fid: str | None, name: str) -> str:
    """滑鼠移過去時，欄位樹要標示的節點（見 HOVER_JS）。"""
    return "" if fid is None else f' data-node="{html.escape(fid)}" title="{html.escape(name)}"'


Mark = tuple[str, str, bool]           # (欄位 id, 標示文字, 型別不確定)


def _render_spans(text: str, spans: list[tuple[int, int, Mark]]) -> str:
    out, pos = [], 0
    for s, e, (fid, tag, unc) in sorted(spans, key=lambda x: x[:2]):
        if s < pos:
            continue
        out.append(html.escape(text[pos:s]))
        color = COLOR_UNCERTAIN if unc else COLOR_OK
        out.append(f'<mark style="background:{color};padding:0 1px;"{_node_attr(fid, tag)}>'
                   f'{html.escape(text[s:e]) or "&nbsp;"}{_badge(tag)}</mark>')
        pos = e
    out.append(html.escape(text[pos:]))
    return "".join(out)


def _wrap(body: str, whole: list[Mark]) -> str:
    if not whole:
        return body
    color = COLOR_UNCERTAIN if any(u for _, _, u in whole) else COLOR_OK
    return (f'<span style="background:{color}"{_node_attr(whole[0][0], whole[0][1])}>{body}'
            + "".join(_badge(t) for _, t, _ in whole) + "</span>")


def render_html(doc: Document, fields: list[Field], uncertain: set[str] = frozenset()) -> str:
    """fields：欄位樹（只傳啟用的節點）。每個欄位標示在它的位置（整格、格內一段、段落中的幾個字）。"""
    whole: dict[str, list[Mark]] = {}                       # 儲存格或段落路徑 → 整格／整段的欄位
    spans: dict[str, list[tuple[int, int, Mark]]] = {}      # 段落路徑 → 段落中幾個字的欄位
    for f, unc in _field_marks(fields, uncertain):
        node = f.location.node
        if not node:
            continue
        mark = (f.id, f.label or "（無標籤）", unc)
        if f.location.span is not None:
            spans.setdefault(node, []).append((f.location.span[0], f.location.span[1], mark))
        else:
            whole.setdefault(node, []).append(mark)

    def cell_html(cell: Cell) -> tuple[str, str]:
        """（td 的樣式與屬性, 內容）。"""
        marks = whole.get(cell.path, [])
        style, attr = ST_TD, ""
        if marks:
            color = COLOR_UNCERTAIN if any(u for _, _, u in marks) else COLOR_OK
            style += f"background:{color};"
            attr = _node_attr(marks[0][0], marks[0][1])
        inner, pi = [], 0
        n_paras = len(cell.paragraphs)                      # 尾端的空段落不顯示
        for ch in cell.children:
            if isinstance(ch, Paragraph):
                if pi < n_paras:
                    inner.append(_wrap(_render_spans(ch.text, spans.get(ch.path, [])), whole.get(ch.path, [])))
                pi += 1
            else:
                inner.append(table_html(ch))
        badges = "".join(_badge(t) for _, t, _ in marks)
        return f'style="{style}"{attr}', (f'<span style="{ST_COORD}">{html.escape(cell.path)}</span>'
                                          + "<br>".join(inner) + badges)

    def table_html(block: Table) -> str:
        parts = [f'<table style="{ST_TABLE}">']
        origins = {(c.row, c.col): c for c in block.cells}
        for r in range(block.n_rows):
            parts.append("<tr>")
            for c in range(block.n_cols):
                cell = origins.get((r, c))
                if cell is None:
                    if block.cell_at(r, c) is None:
                        parts.append(f'<td style="{ST_TD}"></td>')      # 格線上沒有儲存格（PDF 不規則表格）
                    continue
                attrs, content = cell_html(cell)
                parts.append(f'<td rowspan="{cell.rowspan}" colspan="{cell.colspan}" {attrs}>{content}</td>')
            parts.append("</tr>")
        parts.append("</table>")
        return "".join(parts)

    parts = [f'<div style="{ST_ROOT}">']
    for block in doc.blocks:
        if isinstance(block, Paragraph):
            body = _wrap(_render_spans(block.text, spans.get(block.path, [])), whole.get(block.path, []))
            parts.append(f'<p style="{ST_P}"><span style="{ST_PTAG}">{html.escape(describe_path(block.path))}'
                         f'</span>{body}</p>')
            continue
        cap = f"表格 {block.path}" + (f"（工作表：{html.escape(block.sheet_name)}）" if block.sheet_name else "")
        parts.append(f'<div style="{ST_CAP}">{cap}</div>{table_html(block)}')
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
    # 標示文字是欄位名稱（多半是中文）：中文字型優先，Arial 沒有中文字形
    for name in ("msjh.ttc", "mingliu.ttc", "kaiu.ttf", "NotoSansCJK-Regular.ttc", "arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def field_bbox(doc: Document, loc: Location) -> tuple[int | None, BBox | None]:
    """欄位在 PDF 頁面上的 (頁碼, bbox)；位置沒有 bbox 時改用儲存格範圍。"""
    if loc.bbox is not None:
        return loc.page, loc.bbox
    w = doc.where(loc.node)
    if w is not None:
        if w.cell is not None and w.cell.bbox is not None:
            return w.page, w.cell.bbox
        if isinstance(w.node, Paragraph) and w.node.bbox is not None:
            return w.page, w.node.bbox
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
            tag = f.label or "（無標籤）"              # 流水號不顯示給使用者，標示用標籤
            tw = draws[pno].textlength(tag, font=font)
            draws[pno].rectangle([x, y - font.size - 2, x + tw + 4, y], fill=(*rgb, 220))
            draws[pno].text((x + 2, y - font.size - 2), tag, fill=(255, 255, 255, 255), font=font)

    if highlight is not None:
        rect(highlight[0], highlight[1], RGBA_HIGHLIGHT, 50, 3)

    return [Image.alpha_composite(im, ov).convert("RGB") for im, ov in zip(pages, overlays)]


# ================================================================ 可捲動的預覽框

# 滑鼠移到預覽中的欄位（帶 data-node 的元素）時：預覽上框起來，欄位樹上對應的節點（.st-key-{tree_prefix}{id}）
# 加上紅框並捲到看得見的位置；點一下就按下該節點的按鈕（選取它）。
HOVER_JS = """
<script>
(function () {
  const box = document.getElementById("__BOX__");
  if (!box) return;
  const inner = box.querySelector(".pv-inner");
  const fit = () => {
    if (box.dataset.fit !== "1" || !inner) return;
    inner.style.zoom = 1;
    inner.style.zoom = Math.min(1, (box.clientWidth - 14) / inner.scrollWidth);
  };
  fit();
  new ResizeObserver(fit).observe(box);

  const node = (id) => document.querySelector(".st-key-__PREFIX__" + CSS.escape(id));
  let cur = null, hl = null;
  const clear = () => {
    if (cur) { cur.style.outline = ""; cur = null; }
    if (hl) { hl.style.outline = ""; hl = null; }
  };
  box.addEventListener("mouseover", (e) => {
    const t = e.target.closest("[data-node]");
    if (t === cur) return;
    clear();
    if (!t || !box.contains(t)) return;
    cur = t;
    t.style.outline = "2px solid #ff4b4b";
    hl = node(t.dataset.node);
    if (hl) {
      hl.style.outline = "2px solid #ff4b4b";
      hl.scrollIntoView({block: "nearest"});
    }
  });
  box.addEventListener("click", (e) => {
    const t = e.target.closest("[data-node]");
    if (!t || !box.contains(t)) return;
    const el = node(t.dataset.node);
    const b = el && el.querySelector("button");
    if (b) b.click();
  });
  box.addEventListener("mouseleave", clear);
  box.addEventListener("scroll", clear);
})();
</script>
"""


def pdf_hotspots(doc: Document, fields: list[Field], page: int) -> list[tuple[str, str, tuple[float, float, float, float]]]:
    """PDF 第 page 頁上每個欄位的 (欄位 id, 標籤, 以頁面百分比表示的 左、上、寬、高)，供滑鼠對應。"""
    if not (0 <= page < len(doc.page_sizes)):
        return []
    pw, ph = doc.page_sizes[page]
    out = []
    for f, _ in _field_marks(fields, set()):
        pno, bbox = field_bbox(doc, f.location)
        if pno != page or bbox is None:
            continue
        x0, top, x1, bottom = bbox
        out.append((f.id, f.label or "（無標籤）",
                    (x0 / pw * 100, top / ph * 100, max(x1 - x0, 2) / pw * 100, max(bottom - top, 2) / ph * 100)))
    return out


def scroll_box(content: str | Image.Image, height: int | str, zoom: int = 100, *, fit: bool = False,
               hotspots: list | None = None, tree_prefix: str | None = None, box_id: str = "pv-box") -> str:
    """把預覽內容包在可上下左右捲動的框內，避免寬表格或放大的頁面被裁掉。
    height：框的高度，整數為 px，字串為 CSS（例如 "calc(100vh - 10rem)"，讓框和視窗一樣高、捲軸不落在畫面外）。
    content 為 HTML 字串或 PDF 頁面圖片；zoom：圖片 100 = 符合框寬，HTML 為縮放比例；
    fit=True 時 HTML 自動縮小到符合框寬（需要 JavaScript，見 HOVER_JS）。
    hotspots（PDF，見 pdf_hotspots）、tree_prefix（欄位樹節點的元件 key 前綴）：滑鼠移到欄位時標示樹上的節點、點一下選取。
    有 tree_prefix 時回傳的 HTML 含 <script>，要用 st.html(..., unsafe_allow_javascript=True)。"""
    h = f"{height}px" if isinstance(height, int) else height
    if isinstance(content, Image.Image):
        buf = io.BytesIO()
        content.save(buf, format="PNG", optimize=True)
        data = base64.b64encode(buf.getvalue()).decode("ascii")
        spots = "".join(
            f'<div{_node_attr(fid, name)} style="position:absolute;left:{x:.3f}%;cursor:pointer;'
            f'top:{y:.3f}%;width:{w:.3f}%;height:{hh:.3f}%;"></div>'
            for fid, name, (x, y, w, hh) in (hotspots or []))
        inner = (f'<div style="position:relative;width:{zoom}%;">'
                 f'<img src="data:image/png;base64,{data}" alt="範本預覽" '
                 f'style="width:100%;max-width:none;height:auto;display:block;">{spots}</div>')
        fit = False
    else:
        style = "" if fit else f"zoom:{zoom / 100:g};"
        inner = f'<div class="pv-inner" style="width:max-content;{style}">{content}</div>'
    out = (f'<div id="{box_id}" data-fit="{1 if fit else 0}" style="height:{h};overflow:auto;'
           f'border:1px solid #ddd;border-radius:6px;padding:6px;background:#fff;box-sizing:border-box;">'
           f'{inner}</div>')
    if tree_prefix:
        out += HOVER_JS.replace("__BOX__", box_id).replace("__PREFIX__", tree_prefix)
    return out


# ================================================================ 統一入口

def render_preview(doc: Document, schema: FormSchema, source: bytes, uncertain: set[str] = frozenset(),
                   show_grid: bool = False, highlight: tuple[int, BBox] | None = None
                   ) -> str | list[Image.Image]:
    """Word、Excel 回傳 HTML 字串；PDF 回傳每頁一張圖片。"""
    if doc.source_format == "pdf":
        return render_pdf_pages(doc, schema.fields, source, uncertain, show_grid, highlight)
    return render_html(doc, schema.fields, uncertain)
