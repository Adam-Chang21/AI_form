"""detect_fields(doc) → list[FieldCandidate]（規格第 5 節）。

步驟：① 儲存格分類 → ② 表格型規則 → ③ 行內樣式規則 → ④ 型別推斷 → ⑤ 合併與去重 → ⑥ 區塊切分 →【LLM-H2】AI 判斷
AI 判斷是必要階段，不可關閉；連不上模型時 detect_fields 拋出 LLMUnavailableError。
detect_rules 只跑規則（不含 AI），僅供單元測試與 evaluate 的「只用規則」基準比較，介面一律使用 detect_fields。
"""
from __future__ import annotations

import re

from ..config import get_config
from ..ir import Document, Paragraph, Table, path_key
from ..models import Anchor, FieldCandidate, Location
from ..text_utils import clean_label
from . import llm_hooks
from .classify import classify_text
from .inline_rules import detect_in_cell, detect_in_paragraph, detect_prompts_in_cell
from .regions import assign_regions
from .table_rules import (
    TableContext,
    apply_table_rules,
    qualify_duplicate_labels,
    qualify_row_groups,
    rule_t7,
)
from .type_infer import infer_type

__all__ = ["detect_fields", "detect_rules", "merge_and_dedupe", "infer_anchor", "split_node", "PRIORITY"]

# 同一個填寫位置被多條規則命中時的優先序（前者優先）。I5 屬於 I2 的附屬欄位，與 I2 同級。
PRIORITY = ["T3", "T5", "T8", "I2", "I5", "I4", "T1", "T4", "I1", "T2", "T6", "T9", "I7", "I3", "I6", "T10", "T7"]
INFERRED_RULES = {"T1", "T2", "T4", "T6", "T7", "T10", "I1", "I5", "I6", "I7"}
NOTE_LOW = "可能是欄位（規則不確定），預設不啟用"


def detect_fields(doc: Document, cfg: dict | None = None, llm_client=None, source: bytes | None = None,
                  images=None, progress=None) -> list[FieldCandidate]:
    """規則＋AI。progress(說明, 已問完的題數, 總題數)：AI 判斷的進度回報（介面顯示用）。llm_client：測試用（例如 FakeClient）；省略時依設定檔連線本機模型。
    source：範本原檔（AI 判斷要讀 Word 表格的對角斜線、產生位置附近的放大圖）。
    images：附圖來源（測試用）；省略時依原檔產生（core/llm/images.py），沒有原檔時只給文字。"""
    return _detect(doc, cfg, use_llm=True, llm_client=llm_client, source=source, images=images, progress=progress)


def detect_rules(doc: Document, cfg: dict | None = None) -> list[FieldCandidate]:
    """只用規則（不含 AI）。僅供單元測試與評估基準使用。"""
    return _detect(doc, cfg, use_llm=False)


def _detect(doc: Document, cfg: dict | None, use_llm: bool, llm_client=None, source: bytes | None = None,
            images=None, progress=None) -> list[FieldCandidate]:
    cfg = cfg or get_config()
    dcfg = cfg.get("detect", {})
    max_len = dcfg.get("label_max_len", 12)
    cb_len = dcfg.get("checkbox_label_max_len", 30)
    disabled = frozenset(dcfg.get("disabled_rules", []))
    out: list[FieldCandidate] = []
    for bi, block in enumerate(doc.blocks):
        if isinstance(block, Table):
            for t in _with_nested(block):                  # 巢狀表格也是表格，同樣偵測
                out += _detect_table(t, bi, dcfg, max_len, cb_len, disabled)
        else:
            out += detect_in_paragraph(doc, bi, block, cb_len, label_below="I7" not in disabled)
    # 行內規則（I1～I6）在同一次掃描中產生，無法個別跳過，停用時直接去掉結果
    out = [c for c in out if c.detected_by not in disabled]

    # ④ 型別推斷（I2～I4 已確定型別者不再推斷）
    for c in out:
        if c.detected_by in INFERRED_RULES:
            # 以欄位本身的標籤為準；判斷不出來時再連同上層（「…approval…」之下的「Date」）一起看
            g = infer_type(c.label)
            if g.uncertain and c.parents:
                g2 = infer_type(" ".join([*(p.label for p in c.parents), c.label]))
                if not g2.uncertain:
                    g = g2
            c.type, c.format_hint, c.type_uncertain = g.type, g.format_hint, g.uncertain
            if c.detected_by == "I5":                       # 選項附帶的說明（「其他：____」）一律是文字
                c.type, c.format_hint, c.type_uncertain = "text", None, False

    out = merge_and_dedupe(out, doc)
    assign_regions(doc, out)                                # ⑥ 區塊切分（供 LLM 以區塊為單位判斷）
    if use_llm:
        out = llm_hooks.review_candidates(out, doc, cfg, llm_client, source, images, progress)   # 【LLM-H2】AI 判斷
    for c in out:
        if c.confidence == "low":
            c.add_note(NOTE_LOW)
        if c.type_uncertain:
            c.add_note("型別不確定")
        for ch in c.children:
            if ch.type_uncertain:
                ch.add_note("型別不確定")
    return out


def _detect_table(table: Table, bi: int, dcfg: dict, max_len: int, cb_len: int,
                  disabled: frozenset[str] = frozenset()) -> list[FieldCandidate]:
    ctx = TableContext.build(table, bi, max_len)
    cands = apply_table_rules(ctx, dcfg.get("enable_detail_table", True), dcfg.get("detail_min_blank_rows", 2),
                              disabled)
    for cell in sorted(table.cells, key=lambda c: (c.row, c.col)):
        if ctx.cls(cell) == "inline" and not ctx.is_used(cell):
            found = detect_in_cell(ctx, cell, cb_len)
            if found:
                ctx.use(cell)
            cands += found
    # 預留文字（T7，低信心）：須在 I6 之前，否則「收件者：」這類標題格會先被當成提示句
    if "T7" not in disabled:
        cands += rule_t7(ctx)
    # 說明文字格中以冒號結尾的提示句（I6），提示句下方留白
    for cell in sorted(table.cells, key=lambda c: (c.row, c.col)):
        if ctx.cls(cell) == "title" and not ctx.is_used(cell):
            found = detect_prompts_in_cell(ctx, cell)
            if found:
                ctx.use(cell)
            cands += found
    cands += qualify_row_groups(ctx, cands, checkbox="T9" not in disabled)
    qualify_duplicate_labels(ctx, cands)
    return cands


def _with_nested(table: Table) -> list[Table]:
    out = [table]
    for c in table.cells:
        for sub in c.tables():
            out += _with_nested(sub)
    return out


# ---------------------------------------------------------------- ⑤ 合併與去重

_CELL_PARA_RE = re.compile(r"^(?P<cell>.*/C\d+)(?:/P(?P<p>\d+))?$")


def split_node(node: str | None) -> tuple[str | None, int | None]:
    """位置 → （所在的儲存格或段落路徑, 格內第幾段）。整格或表格外段落時段落為 None。"""
    if not node:
        return None, None
    m = _CELL_PARA_RE.match(node)
    if m:
        return m["cell"], (int(m["p"]) - 1 if m["p"] else None)
    return node, None


def _order_key(c: FieldCandidate, doc: Document | None = None) -> tuple:
    loc = c.location
    base = doc.order_key(loc.node) if doc is not None else path_key(loc.node)
    return (*base, loc.span[0] if loc.span else -1)


def _overlaps(a: FieldCandidate, b: FieldCandidate) -> bool:
    if {a.detected_by, b.detected_by} == {"I2", "I5"}:
        return False                             # I5 是 I2 的附屬欄位
    for x, y in ((a, b), (b, a)):                # 掛在選擇題底下的欄位（選項後面的底線、日期）是附屬欄位
        if x.detected_by == "I2" and any(p.node == x.location.node and p.label == x.label for p in y.parents):
            return False
    la, lb = a.location, b.location
    (ca, pa), (cb, pb) = split_node(la.node), split_node(lb.node)
    if ca != cb:
        return False
    if pa is not None and pb is not None and pa != pb:
        return False
    if la.span is None or lb.span is None:
        return True
    (s1, e1), (s2, e2) = la.span, lb.span
    if s1 == e1 or s2 == e2:                     # 長度 0 的區段（繪製底線的插入點）
        return s1 == s2 or (s1 < s2 < e1) or (s2 < s1 < e2)
    return s1 < e2 and s2 < e1


def merge_and_dedupe(cands: list[FieldCandidate], doc: Document | None = None) -> list[FieldCandidate]:
    """同一個填寫位置只留優先序最高的規則結果，依文件順序排列。同名欄位不改標籤，由欄位樹上的位置區分。"""
    rank = {r: i for i, r in enumerate(PRIORITY)}
    kept: list[FieldCandidate] = []
    for c in sorted(cands, key=lambda c: (rank.get(c.detected_by, len(PRIORITY)), _order_key(c, doc))):
        if any(_overlaps(c, k) for k in kept):
            continue
        kept.append(c)
    kept.sort(key=lambda c: _order_key(c, doc))
    return kept


# ---------------------------------------------------------------- 手動新增欄位的 anchor

def infer_anchor(doc: Document, loc: Location, label_max_len: int = 12) -> Anchor | None:
    """依位置自動推算 anchor：取該位置左側或上方最近的 label 儲存格或文字。"""
    w = doc.where(loc.node)
    if w is not None:
        if w.cell is not None and w.table is not None:
            cell, table = w.cell, w.table
            if loc.span and w.paragraph is not None and w.paragraph < len(cell.paragraphs):
                before = clean_label(cell.paragraphs[w.paragraph][: loc.span[0]])
                if before:
                    return Anchor(label_text=before[-label_max_len:], direction="inline")
            for nb, direction in ((table.left_of(cell), "right"), (table.above(cell), "below")):
                if nb is not None and classify_text(nb.text, label_max_len) == "label":
                    return Anchor(label_text=clean_label(nb.text), direction=direction)
            return None
        if isinstance(w.node, Paragraph):
            block = w.node
            end = loc.span[0] if loc.span else len(block.text)
            before = clean_label(block.text[:end])
            if before:
                return Anchor(label_text=before[-label_max_len:], direction="inline")
            return None
    # PDF 手動框選區域：同一頁中，左側同高度或上方最近的文字
    if loc.page is not None and loc.bbox is not None:
        x0, top, x1, bottom = loc.bbox
        best = None
        for b in doc.blocks:
            if not isinstance(b, Paragraph) or b.page != loc.page or b.bbox is None:
                continue
            bx0, btop, bx1, bbottom = b.bbox
            same_line = btop < bottom and bbottom > top and bx1 <= x0 + 2
            above = bbottom <= top + 2 and bx0 < x1 and bx1 > x0
            if not (same_line or above):
                continue
            d = (x0 - bx1) if same_line else (top - bbottom) + 1000
            if best is None or d < best[0]:
                best = (d, b, "right" if same_line else "below")
        if best:
            text = clean_label(best[1].text)
            if text:
                return Anchor(label_text=text[-label_max_len:], direction=best[2])
    return None
