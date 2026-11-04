"""③ 行內樣式規則（規格 5.4）：I1～I5。在表格儲存格的每個段落、以及表格外的段落上執行。

`scan_inline(text)` 只處理字串，回傳命中結果（含字元區段）；
`detect_in_cell()`、`detect_in_paragraph()` 再把結果轉成 FieldCandidate（含位置、標籤補找）。
PDF 段落的 BlankSpan（繪製的底線）會先以「____」插入成虛擬文字，視同底線字元處理。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..ir import BBox, Cell, Document, Paragraph
from ..models import Anchor, FieldCandidate, Location
from ..text_utils import BOX_MARKS, CHECK_MARKS, clean_label, is_blank
from .classify import find_dates
from .table_rules import TableContext

_MARKS = re.escape(CHECK_MARKS)
LABEL_CHARS = rf"[^：:\s_＿，,。；;、()（）{_MARKS}]"
I1_RE = re.compile(rf"(?P<label>{LABEL_CHARS}{{1,12}})\s*[：:]\s*(?P<blank>[_＿]{{2,}}|　{{2,}}|\s{{3,}})")
OPTION_RE = re.compile(rf"[{_MARKS}]\s*(?P<opt>[^{_MARKS}\s]*)")
OTHER_BLANK_RE = re.compile(r"\s*[：:]?\s*(?P<blank>[_＿]{2,}|[（(][\s　_＿]*[）)]|　{2,})")
ERA_TOKENS = {"中華民國", "民國", "西元", "公元"}
RANGE_WORDS = {"至", "到", "~", "～", "－", "-", "—", "起至", "迄"}
VIRTUAL_BLANK = "____"


@dataclass
class InlineHit:
    rule: str                      # I1～I5
    span: tuple[int, int]          # 欄位在文字中的區段（I1、I5 為填寫區；I2 為整組選項）
    label: str | None              # 由文字本身取得的標籤；None 表示需要向外補找
    type: str = "text"
    options: list[str] = field(default_factory=list)
    group: int | None = None       # I2 與其 I5 的群組編號
    suffix: str = ""               # 標籤需向外補找時附加的後綴（例如日期區間的「（起）」）


def _label_from_prefix(prefix: str) -> str | None:
    """取前方文字中最後一個「標籤」片段：以空白、標點、填寫區切開後取最後一段。"""
    p = prefix.rstrip(" \t　")
    p = re.sub(r"[：:]\s*$", "", p)
    tokens = [t for t in re.split(r"[\s_＿，,。；;、]+", p) if t]
    while tokens:
        tok = clean_label(tokens.pop())
        if not tok or tok in ERA_TOKENS or tok in RANGE_WORDS:
            continue
        if re.search(r"[：:]", tok):                  # 「姓名：王」→ 取冒號前
            tok = clean_label(re.split(r"[：:]", tok)[0])
        return tok[-12:] if tok else None
    return None


def _clean_option(opt: str) -> str:
    opt = re.sub(r"[：:]?[\s_＿　()（）]*$", "", opt)
    return opt.strip("：: ")


def scan_inline(text: str, checkbox_label_max_len: int = 30) -> list[InlineHit]:
    hits: list[InlineHit] = []

    # ---- I2 / I3 / I5：勾選選項 ----
    marks = list(OPTION_RE.finditer(text))
    groups: list[dict] = []
    prev_end = 0
    for m in marks:
        between = text[prev_end:m.start()]
        if not groups or not is_blank(between):
            groups.append({"prefix": text[prev_end:m.start()] if groups else text[:m.start()], "marks": []})
        groups[-1]["marks"].append(m)
        prev_end = m.end()
    for gi, g in enumerate(groups):
        ms: list[re.Match] = g["marks"]
        label = _label_from_prefix(g["prefix"])
        if len(ms) >= 2:
            opts = [_clean_option(m.group("opt")) for m in ms]
            span = (ms[0].start(), ms[-1].end())
            hits.append(InlineHit("I2", span, label, type="choice", options=[o for o in opts if o], group=gi))
            # I5：選項中含「其他」且後面接底線或括號空白
            for k, m in enumerate(ms):
                opt = m.group("opt")
                if "其他" not in opt:
                    continue
                seg_end = ms[k + 1].start() if k + 1 < len(ms) else len(text)
                pos = m.start("opt") + opt.index("其他") + 2
                bm = OTHER_BLANK_RE.match(text, pos, seg_end)
                if bm:
                    hits.append(InlineHit("I5", (bm.start("blank"), bm.end("blank")),
                                          f"{label}＿其他說明" if label else None, group=gi))
        elif ms[0].group(0)[0] in BOX_MARKS:
            m = ms[0]
            end = len(text) if gi + 1 >= len(groups) else groups[gi + 1]["marks"][0].start()
            body = clean_label(m.group("opt") + text[m.end():end])
            body = body[:checkbox_label_max_len] or label
            hits.append(InlineHit("I3", (m.start(), m.end() + len(text[m.end():end].rstrip())),
                                  body or None, type="checkbox"))

    # ---- I4：日期 ----
    dates = find_dates(text)
    prev = 0
    date_hits: list[InlineHit] = []
    for m in dates:
        start = m.start()            # 含「年」之前的填寫空間
        label = _label_from_prefix(text[prev:start])
        date_hits.append(InlineHit("I4", (start, m.end()), label, type="date"))
        prev = m.end()
    # 「年月日 至 年月日」→ 起、迄
    for a, b in zip(date_hits, date_hits[1:]):
        between = text[a.span[1]:b.span[0]].strip(" \t　_＿")
        if between in RANGE_WORDS and b.label is None:
            base = a.label
            a.label = f"{base}（起）" if base else None
            b.label = f"{base}（迄）" if base else None
            if base is None:
                a.suffix, b.suffix = "（起）", "（迄）"
    hits += date_hits

    # ---- I1：標籤＋底線或空白 ----
    for m in I1_RE.finditer(text):
        label = clean_label(m.group("label"))
        if not label:
            continue
        hits.append(InlineHit("I1", (m.start("blank"), m.end("blank")), label))

    return sorted(hits, key=lambda h: h.span)


# ================================================================ 虛擬文字（PDF 繪製底線）

@dataclass
class VirtualText:
    text: str
    orig: list[int]                 # 虛擬文字每個字元對應的原始位置（插入字元為插入點）
    inserted: list[int | None]      # 插入字元所屬的 BlankSpan 索引

    def map_span(self, span: tuple[int, int]) -> tuple[int, int]:
        vs, ve = span
        idx = range(vs, min(ve, len(self.orig)))
        if not idx:
            p = self.orig[vs] if vs < len(self.orig) else (self.orig[-1] + 1 if self.orig else 0)
            return (p, p)
        start = min(self.orig[v] for v in idx)
        end = max((self.orig[v] + 1) if self.inserted[v] is None else self.orig[v] for v in idx)
        return (start, max(start, end))

    def blank_spans_in(self, span: tuple[int, int]) -> set[int]:
        return {self.inserted[v] for v in range(span[0], min(span[1], len(self.inserted)))
                if self.inserted[v] is not None}


def virtual_text(p: Paragraph) -> VirtualText:
    text = p.text
    by_offset: dict[int, list[int]] = {}
    for i, bs in enumerate(p.blank_spans):
        by_offset.setdefault(min(max(bs.char_offset, 0), len(text)), []).append(i)
    chars: list[str] = []
    orig: list[int] = []
    ins: list[int | None] = []
    for i in range(len(text) + 1):
        for bi in by_offset.get(i, []):
            for ch in VIRTUAL_BLANK:
                chars.append(ch)
                orig.append(i)
                ins.append(bi)
        if i < len(text):
            chars.append(text[i])
            orig.append(i)
            ins.append(None)
    return VirtualText("".join(chars), orig, ins)


def _paragraph_bbox(p: Paragraph, vt: VirtualText, vspan: tuple[int, int]) -> BBox | None:
    if p.bbox is None:
        return None
    boxes: list[BBox] = [p.blank_spans[i].bbox for i in vt.blank_spans_in(vspan)]
    for v in range(vspan[0], min(vspan[1], len(vt.orig))):
        if vt.inserted[v] is None and vt.orig[v] < len(p.char_x):
            x0, x1 = p.char_x[vt.orig[v]]
            boxes.append((x0, p.bbox[1], x1, p.bbox[3]))
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


# ================================================================ 轉成 FieldCandidate

DEFAULT_LABELS = {"I1": "欄位", "I2": "選項", "I3": "核取方塊", "I4": "日期", "I5": "其他說明"}


def _to_candidate(hit: InlineHit, label: str, loc: Location, direction: str) -> FieldCandidate:
    if hit.label is None and hit.suffix:
        label = f"{label}{hit.suffix}"
    return FieldCandidate(
        label=label, type=hit.type, options=list(hit.options), location=loc, detected_by=hit.rule,
        anchor=Anchor(label_text=label, direction=direction))


def _finalize_i5(cands: list[tuple[InlineHit, FieldCandidate]]) -> None:
    """I5 欄位的標籤若取不到，改用所屬 I2 群組的標籤。"""
    by_group = {h.group: c for h, c in cands if h.rule == "I2"}
    for h, c in cands:
        if h.rule == "I5" and h.label is None and h.group in by_group:
            c.label = f"{by_group[h.group].label}＿其他說明"
            if c.anchor:
                c.anchor.label_text = by_group[h.group].label


def detect_in_cell(ctx: TableContext, cell: Cell, checkbox_label_max_len: int = 30) -> list[FieldCandidate]:
    out: list[tuple[InlineHit, FieldCandidate]] = []
    left = ctx.table.left_of(cell)
    left_label = None
    if left is not None and ctx.cls(left) == "label":
        left_label = clean_label(left.text)
    for pi, ptext in enumerate(cell.paragraphs):
        for hit in scan_inline(ptext, checkbox_label_max_len):
            label, direction = hit.label, "inline"
            if label is None and left_label:
                label, direction = left_label, "right"
                ctx.use(left)
            if label is None and pi > 0:
                prev = clean_label(cell.paragraphs[pi - 1])
                if prev and len(prev) <= 12:
                    label = prev
            loc = ctx.location(cell, paragraph=pi, span=hit.span)
            out.append((hit, _to_candidate(hit, label or DEFAULT_LABELS[hit.rule], loc, direction)))
    _finalize_i5(out)
    return [c for _, c in out]


def detect_in_paragraph(doc: Document, block: int, p: Paragraph,
                        checkbox_label_max_len: int = 30) -> list[FieldCandidate]:
    vt = virtual_text(p)
    prev_label = None
    if block > 0 and isinstance(doc.blocks[block - 1], Paragraph):
        t = clean_label(doc.blocks[block - 1].text)
        if t and len(t) <= 12:
            prev_label = t
    hits = scan_inline(vt.text, checkbox_label_max_len)
    # 繪製底線（BlankSpan）若未被 I1 等規則涵蓋：左側同一行的文字即為標籤（例如 Excel 的「申請人」＋下框線）
    for bi in range(len(p.blank_spans)):
        vpos = [v for v, x in enumerate(vt.inserted) if x == bi]
        if not vpos or any(h.span[0] <= vpos[0] < h.span[1] for h in hits):
            continue
        label = _label_from_prefix(vt.text[:vpos[0]])
        if label:
            hits.append(InlineHit("I1", (vpos[0], vpos[-1] + 1), label))
    hits.sort(key=lambda h: h.span)
    out: list[tuple[InlineHit, FieldCandidate]] = []
    for hit in hits:
        label = hit.label or (prev_label if hit.rule in ("I2", "I4") else None)
        loc = Location(block=block, span=vt.map_span(hit.span), page=p.page,
                       bbox=_paragraph_bbox(p, vt, hit.span))
        out.append((hit, _to_candidate(hit, label or DEFAULT_LABELS[hit.rule], loc, "inline")))
    _finalize_i5(out)
    return [c for _, c in out]
