"""⑥ 區塊切分：把文件切成適合 LLM 一次處理的小區塊（見 docs/llm_design.md）。

- 表格：在「分節列」切開。分節列是某個儲存格從該列開始、且
  （a）以項目編號開頭（例如「(K)需修改文件」「三、」），或
  （b）為有文字的格子（title 或 label）、跨 ≥ 2 欄且橫跨 ≥ 1/3 表格寬度（例如「相關單位（會簽）」）。
  另外每個區塊最多 max_cells 個儲存格，超過時在列的邊界切開。
- 表格外的段落：兩個表格之間連續的段落為一個區塊，最多 max_paragraphs 段。

區塊代號：表格為「{表格路徑}:R{起}-R{迄}」（列號從 1 起算），段落為「P{起}-{迄}」（區塊索引）。
欄位依其位置的起始列歸屬區塊。`region_text()` 產生給 LLM 看的區塊文字（含儲存格座標）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..ir import Document, Paragraph, Table
from ..models import FieldCandidate
from ..text_utils import compact, is_blank, normalize, strip_enumerator
from .classify import classify_cell

MAX_CELLS = 60
MAX_PARAGRAPHS = 20


@dataclass
class Region:
    id: str
    block_start: int
    block_end: int                 # 含
    row_start: int | None = None   # 表格區塊：0 起算，含
    row_end: int | None = None

    def contains(self, block: int | None, row: int | None) -> bool:
        if block is None or not (self.block_start <= block <= self.block_end):
            return False
        if self.row_start is None or row is None:
            return True
        return self.row_start <= row <= self.row_end


def _is_section_start(table: Table, r: int, label_max_len: int) -> bool:
    for c in table.row_cells(r):
        text = compact(normalize(c.text))
        if is_blank(text):
            continue
        if strip_enumerator(text) != text:
            return True
        if (classify_cell(table, c, label_max_len) in ("title", "label")
                and c.colspan >= 2 and c.colspan * 3 >= table.n_cols):
            return True
    return False


def split_table(doc: Document, bi: int, label_max_len: int = 12, max_cells: int = MAX_CELLS) -> list[Region]:
    table: Table = doc.blocks[bi]
    bounds: list[tuple[int, int]] = []
    start, count = 0, 0
    for r in range(table.n_rows):
        n = len(table.row_cells(r))
        if r > start and (_is_section_start(table, r, label_max_len) or count + n > max_cells):
            bounds.append((start, r - 1))
            start, count = r, 0
        count += n
    if table.n_rows:
        bounds.append((start, table.n_rows - 1))
    return [Region(f"{table.path}:R{a + 1}-R{b + 1}", bi, bi, a, b) for a, b in bounds]


def split_document(doc: Document, label_max_len: int = 12) -> list[Region]:
    regions: list[Region] = []
    run: list[int] = []

    def flush():
        for i in range(0, len(run), MAX_PARAGRAPHS):
            part = run[i:i + MAX_PARAGRAPHS]
            regions.append(Region(f"P{part[0]}-{part[-1]}", part[0], part[-1]))
        run.clear()

    for bi, block in enumerate(doc.blocks):
        if isinstance(block, Paragraph):
            run.append(bi)
            continue
        flush()
        regions += split_table(doc, bi, label_max_len)
    flush()
    return regions


def _block_row(doc: Document, node: str | None) -> tuple[int | None, int | None]:
    """位置所在的頂層區塊編號，以及（表格內時）頂層表格的列號。"""
    w = doc.where(node)
    if w is None or w.block is None:
        return None, None
    bi = doc.block_index(w.block)
    m = re.match(r"/R(\d+)", node[len(w.block.path):]) if isinstance(w.block, Table) else None
    return bi, (int(m[1]) - 1 if m else None)


def assign_regions(doc: Document, cands: list[FieldCandidate], regions: list[Region] | None = None) -> list[Region]:
    regions = regions if regions is not None else split_document(doc)
    for c in cands:
        bi, row = _block_row(doc, c.location.node)
        for rg in regions:
            if rg.contains(bi, row):
                c.region = rg.id
                for ch in c.children:
                    ch.region = rg.id
                break
    return regions


def region_text(doc: Document, region: Region) -> str:
    """給 LLM 看的區塊文字。表格每列一行：「R14：C21「SOP」｜C24「EL」｜C28［空白］」，
    合併儲存格標示跨幾列幾欄；儲存格內換段以「⏎」表示。段落每段一行：「P2：文字」。"""
    lines: list[str] = []
    for bi in range(region.block_start, region.block_end + 1):
        block = doc.blocks[bi]
        if isinstance(block, Paragraph):
            if not is_blank(block.text):
                lines.append(f"P{bi}：{block.text.strip()}")
            continue
        r0 = region.row_start if region.row_start is not None else 0
        r1 = region.row_end if region.row_end is not None else block.n_rows - 1
        for r in range(r0, r1 + 1):
            parts = []
            for c in block.row_cells(r):
                span = ""
                if c.rowspan > 1 or c.colspan > 1:
                    span = f"（跨{c.rowspan}列×{c.colspan}欄）"
                text = "⏎".join(p.strip() for p in c.paragraphs)
                body = "［空白］" if is_blank(text) else f"「{text}」"
                parts.append(f"C{c.col + 1}{span}{body}")
            if parts:
                lines.append(f"R{r + 1}：" + "｜".join(parts))
    return "\n".join(lines)
