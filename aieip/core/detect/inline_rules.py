"""③ 行內樣式規則（規格 5.4）：I1～I6。在表格儲存格的每個段落、以及表格外的段落上執行。

`scan_inline(text)` 只處理字串，回傳命中結果（含字元區段）；
`detect_in_cell()`、`detect_in_paragraph()` 再把結果轉成 FieldCandidate（含位置、標籤補找）。
PDF 段落的 BlankSpan（繪製的底線）會先以「____」插入成虛擬文字，視同底線字元處理。

同一儲存格中，以勾選符號開頭的段落若接在另一組選項之後，視為同一題的延續（例如選項排成多行），
會與前一段合併後一起掃描。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..ir import BBox, Cell, Document, Paragraph, Table
from ..models import Anchor, FieldCandidate, Location, Parent
from ..text_utils import BOX_MARKS, CHECK_MARKS, clean_label, is_blank, label_length, normalize_marks, strip_enumerator
from .choice_rules import CHOICE_RULES, MULTI_RE, NOTE_MULTILINE, attach_to_options, detect_choices
from .classify import I1_RE, find_dates, find_slash_options, i1_blank_span
from .table_rules import TableContext

_MARKS = re.escape(CHECK_MARKS)
# 選項：勾選符號＋選項文字
#   選項文字可含單一半形空白（英文多字選項，例如「□Other External」），但不含括號開頭的說明（「□否 (若是…)」）
OPTION_RE = re.compile(rf"[{_MARKS}]\s*"
                       rf"(?P<opt>[^{_MARKS}\s]*(?: (?![（(])[^{_MARKS}\s]+)*)")
# 選項文字後面接的填寫區：「其他：____」「其他(    )」
OPTION_BLANK_RE = re.compile(r"\s*[：:]?\s*(?P<blank>[_＿]{2,}|[（(][\s　_＿]*[）)]|　{2,})")
_OPTION_CORE_RE = re.compile(r"^(?P<core>.*?)[：:]?[\s_＿　]*(?:[（(][\s　_＿]*[）)]?)?[\s_＿　]*$")
ERA_TOKENS = {"中華民國", "民國", "西元", "公元"}
RANGE_WORDS = {"至", "到", "~", "～", "－", "-", "—", "起至", "迄"}
VIRTUAL_BLANK = "____"
CONT_SEP = "  "                 # 合併延續段落時的分隔（空白 → 前後選項屬於同一組）
# I6：以冒號結尾的提示句，冒號後可接說明括號，例如「二、變更說明：(需交代始末)」
PROMPT_RE = re.compile(r"^(?P<body>.*?[^\s：:])\s*[：:]\s*(?P<note>[（(][^（()）]*[）)])?\s*$")
PROMPT_LABEL_MAX = 30


@dataclass
class InlineHit:
    rule: str                      # I1～I6
    span: tuple[int, int]          # 欄位在文字中的區段（I1、I5 為填寫區；I2 為整組選項）
    label: str | None              # 由文字本身取得的標籤；None 表示需要向外補找
    type: str = "text"
    options: list[str] = field(default_factory=list)
    group: int | None = None       # I2 與其 I5 的群組編號
    range_part: str = ""           # 日期區間的「起」「迄」：欄位標籤是它，上層是區間的標籤
    multiple: bool = False
    note: str | None = None
    confidence: str = "high"


SLASH_GROUP = 10_000                     # 斜線選項的群組編號（與勾選選項的群組區隔）
_CHUNK_SEP_RE = re.compile(r"\t+|[ ]{2,}|　+|[_＿]{2,}|[，,。；;、]")
LABEL_MAX = 12


def _label_from_prefix(prefix: str) -> str | None:
    """取前方文字中最後一個「標籤」片段。
    先以 tab、大段空白、底線、標點切開取最後一段（英文標籤的詞間單一空白保留，例如「Check one」）；
    該段過長時，退回以空白切開取最後一個詞（原本的做法，中文標籤不受影響）。"""
    p = prefix.rstrip(" \t　")
    p = re.sub(r"[：:]\s*$", "", p)
    chunks = [c for c in _CHUNK_SEP_RE.split(p) if c.strip()]
    while chunks:
        tok = clean_label(chunks.pop())
        if not tok or tok in ERA_TOKENS or tok in RANGE_WORDS:
            continue
        if re.search(r"[：:]", tok):                  # 「姓名：王」→ 取冒號前
            tok = clean_label(re.split(r"[：:]", tok)[0])
        if tok and label_length(tok) <= LABEL_MAX:
            return tok
        break
    tokens = [t for t in re.split(r"[\s_＿，,。；;、]+", p) if t]
    while tokens:
        tok = clean_label(tokens.pop())
        if not tok or tok in ERA_TOKENS or tok in RANGE_WORDS:
            continue
        if re.search(r"[：:]", tok):                  # 「姓名：王」→ 取冒號前
            tok = clean_label(re.split(r"[：:]", tok)[0])
        return tok[-12:] if tok else None
    return None


def _option_core(opt: str) -> str:
    m = _OPTION_CORE_RE.match(opt)
    core = m.group("core") if m else opt
    return core.strip("：: 。．.，,")


def scan_inline(text: str, checkbox_label_max_len: int = 30) -> list[InlineHit]:
    text = normalize_marks(text)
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
            seg_text = text[ms[0].start(): groups[gi + 1]["marks"][0].start() if gi + 1 < len(groups) else len(text)]
            opts = [_option_core(m.group("opt")) for m in ms]
            span = (ms[0].start(), ms[-1].end())
            hits.append(InlineHit("I2", span, label, type="choice", options=[o for o in opts if o], group=gi,
                                  multiple=bool(MULTI_RE.search(seg_text))))
            # I5：選項附帶的填寫區（「□其他：____」）
            for k, m in enumerate(ms):
                core = _option_core(m.group("opt"))
                name = "其他" if core.startswith("其他") else core
                blank: tuple[int, int] | None = None
                seg_end = ms[k + 1].start() if k + 1 < len(ms) else len(text)
                pos = m.start("opt") + len(core)
                bm = OPTION_BLANK_RE.match(text, pos, seg_end)
                if bm:
                    blank = (bm.start("blank"), bm.end("blank"))
                if blank is None or not name:
                    continue
                # 選項附帶的說明：標籤是選項本身（「其他」），組樹時掛在所屬的選擇題底下
                hits.append(InlineHit("I5", blank, name, group=gi))
        elif ms[0].group(0)[0] in BOX_MARKS:
            m = ms[0]
            end = len(text) if gi + 1 >= len(groups) else groups[gi + 1]["marks"][0].start()
            body = clean_label(m.group("opt") + text[m.end():end])
            if label_length(body) > checkbox_label_max_len:
                body = body[:checkbox_label_max_len]
            body = body or label
            hits.append(InlineHit("I3", (m.start(), m.end() + len(text[m.end():end].rstrip())),
                                  body or None, type="checkbox"))

    # ---- I2 / I5（斜線分隔）：「Faculty / Library / Admin /」「Admin Department : Accept / Reject」 ----
    if not marks:
        so = find_slash_options(text)
        if so is not None:
            label = clean_label(text[so.label_span[0]:so.label_span[1]]) if so.label_span else None
            hits.append(InlineHit("I2", so.span, label or None, type="choice", options=so.options, group=SLASH_GROUP))
            if so.other_blank:
                hits.append(InlineHit("I5", so.other_blank, so.other_name, group=SLASH_GROUP))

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
            # 「年月日 至 年月日」→ 上層為區間的標籤，欄位為「起」「迄」
            b.label = a.label
            a.range_part, b.range_part = "起", "迄"
    hits += date_hits

    # ---- I1：標籤＋底線或空白 ----
    prev_end = 0
    for m in I1_RE.finditer(text):
        label = clean_label(m.group("label"))
        if not label:
            continue
        # 正規式的標籤不含空白；英文多字標籤（「Name and Title of Person Making Request:」）改取前方完整片段
        full = _label_from_prefix(text[prev_end:m.end("label")])
        if full and full.endswith(label):
            label = full
        hits.append(InlineHit("I1", i1_blank_span(m), label))
        prev_end = m.end()

    # ---- I1（無冒號）：標籤直接接底線，例如「Requested By______」「Item ID ____ Item Description____」 ----
    hits += _scan_label_underline(text, hits)

    # ---- 行尾的「標籤：」（同一段已有其他填寫區時），例如「Assigned to:        Date:」的 Date ----
    if hits:
        tm = _TRAILING_LABEL_RE.search(text)
        if tm and not any(h.span[1] > tm.start("label") for h in hits):
            label = clean_label(tm.group("label"))
            end = len(text.rstrip())
            if label and label_length(label) <= LABEL_MAX:
                hits.append(InlineHit("I1", (end, len(text)), label))

    return sorted(hits, key=lambda h: h.span)


_UNDERLINE_RUN_RE = re.compile(r"[_＿]{3,}")
_TRAILING_LABEL_RE = re.compile(r"(?:	|[ ]{3,}|　{2,})(?P<label>[^\s：:_＿][^：:_＿	]{0,40}?)\s*[：:]\s*$")
_CHUNK_SPLIT_RE = re.compile(r"\t+|[ ]{2,}|　{2,}")


def _scan_label_underline(text: str, hits: list[InlineHit]) -> list[InlineHit]:
    """尚未被其他行內規則涵蓋的底線（≥ 3 個）：標籤取底線前方、以 tab／大段空白／前一條底線分隔的最後一段。
    該段含冒號時取冒號前（「(if any):____」）；冒號前為空時取再前一段（「HIR Account No\\t: H-500… ____」，
    冒號後是預填格式）。標籤為空、過長或含勾選符號時不產生欄位。"""
    out: list[InlineHit] = []
    prev = 0
    for m in _UNDERLINE_RUN_RE.finditer(text):
        start, end = m.span()
        covered = any(h.span[0] < end and start < h.span[1] for h in hits)
        prefix = text[prev:start]
        after_prev_line = prev > 0
        prev = end
        if covered:
            continue
        # 兩條底線之間只夾著括號說明（「____(name)____」）→ 說明屬於前一條底線，不是新欄位
        if after_prev_line and _CAPTION_RE.fullmatch(prefix):
            continue
        chunks = [c for c in _CHUNK_SPLIT_RE.split(prefix) if c.strip()]
        label = None
        while chunks:
            chunk = chunks.pop().strip()
            if re.search(r"[：:]", chunk):
                before = re.split(r"[：:]", chunk)[0].strip()
                if not before:
                    continue                     # 冒號後是預填內容 → 取再前一段
                chunk = before
            if _FORMAT_PREFIX_RE.search(chunk) or chunk.lower() in _CONNECTORS:
                continue                         # 預填格式（「UM.C/625/1/HIR/ ____」「J-____」）或連接詞 → 取再前一段
            label = clean_label(chunk)
            break
        if label is None:
            # 底線本身沒有標籤、緊接著括號說明再接底線（「____(telephone number)____」）→ 以說明為標籤
            cap = _CAPTION_RE.match(text, end)
            if cap and text[cap.end():cap.end() + 1] in ("_", "＿"):
                label = clean_label(cap.group(1))
        if (not label or label_length(label) > PROMPT_LABEL_MAX // 2 or re.search(f"[{_MARKS}]", label)
                or not _WORD_CHAR_RE.search(label)):
            continue
        out.append(InlineHit("I1", (start, end), label))
    return out


_CAPTION_RE = re.compile(r"[（(]([^（()）]+)[）)]")
_FORMAT_PREFIX_RE = re.compile(r"[/／\-－]$")
_CONNECTORS = {"or", "and", "/", "或", "及", "或是"}
_WORD_CHAR_RE = re.compile(r"[A-Za-z0-9㐀-鿿]")


def scan_prompt(text: str) -> InlineHit | None:
    """I6：整段以冒號結尾的提示句（例如「填寫日期*：」「一、申請事由：」），填寫區在提示句之後。
    標籤取最後一個以大段空白或句號分隔的片段，去除項目編號；過長（> 30 字）不視為標籤。"""
    m = PROMPT_RE.match(text)
    if not m:
        return None
    body = re.split(r"\s{3,}|　{2,}|[。；;]", m.group("body"))[-1]
    if re.search(r"[：:]", body):                     # 「註：…編號：」只取最後一個冒號之後
        body = re.split(r"[：:]", body)[-1]
    label = clean_label(strip_enumerator(body.strip()))
    if not label or label_length(label) > PROMPT_LABEL_MAX:
        return None
    end = len(text.rstrip())
    note = f"提示：{m.group('note').strip('（()）')}" if m.group("note") else None
    return InlineHit("I6", (end, len(text)), label, note=note)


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
    text = normalize_marks(p.text)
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

DEFAULT_LABELS = {"I1": "欄位", "I2": "選項", "I3": "核取方塊", "I4": "日期", "I5": "其他說明", "I6": "欄位", "I7": "欄位"}


def _to_candidate(hit: InlineHit, label: str, loc: Location, direction: str) -> FieldCandidate:
    parents = []
    if hit.range_part:
        parents, label = [Parent(label=label, node=loc.node)], hit.range_part
    c = FieldCandidate(
        label=label, type=hit.type, options=list(hit.options), multiple=hit.multiple, location=loc,
        detected_by=hit.rule, anchor=Anchor(label_text=label, direction=direction), confidence=hit.confidence,
        parents=parents)
    if hit.note:
        c.add_note(hit.note)
    return c


def _make_candidate(rule: str, label: str, type_: str, options: list[str], multiple: bool, loc: Location,
                    direction: str) -> FieldCandidate:
    """choice_rules 產生欄位用。"""
    return _to_candidate(InlineHit(rule, (0, 0), label, type=type_, options=options, multiple=multiple),
                         label, loc, direction)


def _finalize_i5(cands: list[tuple[InlineHit, FieldCandidate]]) -> None:
    """I5 欄位（選項附帶的說明）的上層是同一次掃描中所屬 I2 群組的選擇題，組樹時掛在它底下。"""
    by_group = {h.group: c for h, c in cands if h.rule == "I2"}
    for h, c in cands:
        if h.rule == "I5" and h.group in by_group:
            q = by_group[h.group]
            c.parents = [*q.parents, Parent(label=q.label, node=q.location.node)]


def _ends_with_option(text: str) -> bool:
    """段落是否以一組選項結尾（最後一個選項之後只剩空白或括號說明）。"""
    ms = list(OPTION_RE.finditer(text))
    if not ms:
        return False
    rest = text[ms[-1].end():].strip(" \t　")
    return not rest or bool(re.fullmatch(r"[（(][^（()）]*[）)]", rest))


def _can_continue(prev: str) -> bool:
    """前一段的選項組能否延續到下一段：至少 2 個選項，或選項前有題目文字。"""
    ms = list(OPTION_RE.finditer(prev))
    if not ms or not _ends_with_option(prev):
        return False
    return len(ms) >= 2 or not is_blank(prev[:ms[0].start()])


def _starts_with_mark(text: str) -> bool:
    t = text.lstrip(" \t　")
    return bool(t) and t[0] in CHECK_MARKS


def cell_segments(paragraphs: list[str], has_question: bool = False) -> list[list[int]]:
    """把儲存格的段落分成要一起掃描的段落組：以勾選符號開頭、且接在選項組之後的段落併入前一組。
    has_question：這一格有題目（左側標籤格或上方欄標題），一段一個選項的清單也併成一組。"""
    segs: list[list[int]] = []
    paragraphs = [normalize_marks(t) for t in paragraphs]
    for pi, text in enumerate(paragraphs):
        last = paragraphs[segs[-1][-1]] if segs else ""
        # 已在延續中的組，只要上一段仍以選項結尾即可繼續（例如中間某行只有一個選項）
        last_text = next((paragraphs[i] for i in reversed(segs[-1]) if paragraphs[i].strip()), "") if segs else ""
        # 上一段本身也只是一個選項（「□委託檢驗申請函。」接「□委託檢驗申請表。」）、且有題目（前一段的題目文字、
        # 左側標籤格或上方欄標題）→ 一段一個選項的直式選項清單，同一組。沒有題目的（「□ 本人同意」「□ 已閱讀」）各自獨立
        #（351 份標準答案中，這種連續段落 22 組只有 2 組各段分屬不同欄位）
        q = segs[-1][0] - 1 if segs else -1
        while q >= 0 and _starts_with_mark(paragraphs[q]):      # 往回跳過前面的選項段落，找題目
            q -= 1
        asked = has_question or (q >= 0 and not is_blank(paragraphs[q]))
        if segs and _starts_with_mark(text) and (
                _can_continue(last) or (len(segs[-1]) > 1 and _ends_with_option(last))
                or (asked and _starts_with_mark(last) and _ends_with_option(last))):
            segs[-1].append(pi)
        elif segs and last_text.rstrip().endswith(("/", "／")) and not _starts_with_mark(text):
            segs[-1].append(pi)                 # 斜線選項延續到下一段（中間的空段落一併納入）
        else:
            segs.append([pi])
    return segs


def detect_in_cell(ctx: TableContext, cell: Cell, checkbox_label_max_len: int = 30) -> list[FieldCandidate]:
    out: list[FieldCandidate] = []
    left = ctx.table.left_of(cell)
    left_label = None
    if left is not None and ctx.cls(left) == "label":
        left_label = clean_label(left.text)
    # 題目：左側有文字的標籤或題目格，或上方的欄標題（中間可隔著內容相同的選項格，例如明細表每列的「□新授權 □終止授權」）
    up = ctx.table.above(cell)
    while up is not None and up.col == cell.col and up.text == cell.text:
        up = ctx.table.above(up)
    has_question = (left is not None and ctx.cls(left) in ("label", "title")) or (
        up is not None and up.col == cell.col and ctx.cls(up) == "label")
    left_free = left is not None and not ctx.is_used(left)       # 左側標籤格還沒被其他規則用掉
    paras = [normalize_marks(t) for t in cell.paragraphs]
    # 格內有勾選框：選擇題、單一勾選框、選項附帶的填寫區由 choice_rules 以整格文字判斷；其餘規則照舊逐段掃描
    has_marks = any(ch in CHECK_MARKS for t in paras for ch in t)
    for seg in cell_segments(cell.paragraphs, has_question):
        offsets: list[int] = []
        parts: list[str] = []
        pos = 0
        for pi in seg:
            offsets.append(pos)
            parts.append(cell.paragraphs[pi])
            pos += len(cell.paragraphs[pi]) + len(CONT_SEP)
        joined = CONT_SEP.join(parts)
        hits = scan_inline(joined, checkbox_label_max_len)
        if not hits and len(seg) == 1:
            p = scan_prompt(joined)
            if p is not None:
                hits = [p]
        if has_marks:
            hits = [h for h in hits if h.rule not in CHOICE_RULES]
        pairs: list[tuple[InlineHit, FieldCandidate]] = []
        for hit in hits:
            k = max(i for i, off in enumerate(offsets) if off <= hit.span[0])
            pi, off = seg[k], offsets[k]
            plen = len(cell.paragraphs[pi])
            span = (hit.span[0] - off, min(hit.span[1] - off, plen))
            label, direction = hit.label, "inline"
            if label is None and left_label:
                label, direction = left_label, "right"
                ctx.use(left)
            if label is None and seg[0] > 0:
                prev = clean_label(cell.paragraphs[seg[0] - 1])
                if prev and label_length(prev) <= LABEL_MAX:
                    label = prev
            if hit.rule == "I2" and len(seg) >= 3 and not hit.multiple:
                hit.note = NOTE_MULTILINE
            if hit.rule == "I6":
                hit.confidence = _prompt_confidence(cell, pi, ctx.table, hit.label)
            loc = ctx.location(cell, paragraph=pi, span=span)
            pairs.append((hit, _to_candidate(hit, label or DEFAULT_LABELS[hit.rule], loc, direction)))
        _finalize_i5(pairs)
        out += [c for _, c in pairs]
    if has_marks:
        def prev_label(pi: int) -> str | None:
            prev = clean_label(cell.paragraphs[pi - 1]) if pi > 0 else ""
            return prev if prev and label_length(prev) <= LABEL_MAX else None

        res = detect_choices(
            paras, lambda pi, span: ctx.location(cell, paragraph=pi, span=span), _make_candidate,
            has_question=has_question, left_label=left_label, prev_label=prev_label,
            label_fallback=_label_from_prefix, default_label=DEFAULT_LABELS,
            checkbox_label_max_len=checkbox_label_max_len)
        if res.used_left:
            ctx.use(left)
        out = attach_to_options(out, res) + res.candidates
    # 左側標籤格是這一格的題目，格內的欄位卻各有自己的標籤（｜(B)等級｜軟體變更：　零件變更：…｜）
    # → 左側標籤成為這些欄位共同的上層。只有一個欄位時不加（｜申請人｜王＿＿＿｜不必多一層）。
    # 格內有獨立勾選框時不加：一段一個「□選項」的格子，左側標籤是這一題的題目，不是上層
    #（標準答案「案件種類」「證明文件（請勾選）」都是一題選擇題）
    if left_label and ctx.cls(left) == "label" and left_free and \
            not any(c.anchor and c.anchor.direction == "right" for c in out):
        tops = [c for c in out if not c.parents]
        if len(tops) >= 2 and not any(c.type == "checkbox" for c in tops):
            for c in out:
                c.parents.insert(0, Parent(label=left_label, node=left.path))
            ctx.use(left)
    return out


PROMPT_SHORT_MAX = 8           # 短提示句（「填寫日期*：」）的標籤長度上限
_OPTION_HEAD_RE = re.compile(r"^[\s　]*([A-Za-z][.．、)）]|[□☐■○●◯])")


def next_is_prompt(text: str | None) -> bool:
    """下一段也是「標籤：」（一連串的填寫列），且不是以選項編號（「B.」）或勾選符號開頭的選項列。"""
    return bool(text) and not _OPTION_HEAD_RE.match(text) and scan_prompt(text) is not None


def _prompt_confidence(cell: Cell, pi: int, table: Table | None = None, label: str | None = None) -> str:
    """提示句後面有空白段落（含解析時去除的尾端空段落）、位於大型合併格（跨 ≥ 3 列）的最後一段、
    或列高留有填寫空間（見 room_ratio）→ 高信心。
    標籤短（≤ PROMPT_SHORT_MAX）時，提示句是格內最後一段、或下一段也是「標籤：」→ 高信心
    （351 份標準答案中這兩種對 243、錯 5；長句多為「注意事項：」「說明：」這類標題）。否則低信心。"""
    short = label is not None and label_length(label) <= PROMPT_SHORT_MAX
    rest = cell.paragraphs[pi + 1:]
    if rest:
        if is_blank(rest[0]):
            return "high"
        return "high" if short and next_is_prompt(rest[0]) else "low"
    if cell.trailing_blank or short:
        return "high"
    if table is not None and (room_ratio(table, cell) or 0) >= ROOM_RATIO:
        return "high"
    return "high" if cell.rowspan >= 3 else "low"


def detect_prompts_in_cell(ctx: TableContext, cell: Cell) -> list[FieldCandidate]:
    """說明文字格（title）中以冒號結尾的提示句 → I6。"""
    out = []
    rt = ctx.table.right_of(cell)
    if rt is not None and ctx.cls(rt) == "blank" and not ctx.is_used(rt):
        # 提示句（較長的標籤，例如「Resource requirements: (personnel , h/w, s/w )」）右側是空白格 → 填寫區在右側
        for pi, text in enumerate(cell.paragraphs):
            hit = scan_prompt(text)
            if hit is not None:
                ctx.use(rt)
                return [_to_candidate(hit, hit.label or "欄位", ctx.location(rt), "right")]
    for pi, text in enumerate(cell.paragraphs):
        hit = scan_prompt(text)
        if hit is None:
            continue
        hit.confidence = _prompt_confidence(cell, pi, ctx.table, hit.label)
        out.append(_to_candidate(hit, hit.label or "欄位", ctx.location(cell, paragraph=pi, span=hit.span),
                                 "inline"))
    if not out:
        # 沒有冒號的短標籤獨占一整列、且列高留有填寫空間（「Reason for the change」下方留白）→ 填寫區在同一格
        texts = [p for p in cell.paragraphs if p.strip()]
        label = clean_label(texts[0]) if len(texts) == 1 else ""
        rt = ctx.table.right_of(cell)
        if (label and not re.search(r"[：:]", texts[0]) and label_length(label) <= LABEL_MAX and rt is None
                and (room_ratio(ctx.table, cell) or 0) >= ROOM_RATIO):
            pi = cell.paragraphs.index(texts[0])
            hit = InlineHit("I6", (len(texts[0].rstrip()), len(texts[0])), label, note="列高留有填寫空間")
            out.append(_to_candidate(hit, label, ctx.location(cell, paragraph=pi, span=hit.span), "inline"))
    return out


ROOM_RATIO = 2.0


def room_ratio(table: Table, cell: Cell) -> float | None:
    """儲存格高度 ÷（表格的單行列高 × 文字行數）。≥ 2 表示文字下方還有至少一行的填寫空間。
    單行列高取各列高度的第 25 百分位（至少 10pt），避免被很矮的間隔列拉低。沒有列高資訊時回傳 None。"""
    hs = table.row_heights
    span = hs[cell.row: cell.row + cell.rowspan] if hs else []
    if not span or any(h is None for h in span):
        return None
    known = sorted(h for h in hs if h)
    base = max(known[len(known) // 4], 10.0)
    lines = max(1, sum(1 for p in cell.paragraphs if p.strip()))
    return sum(span) / (base * lines)


# I7：底線（或虛線）在前、標籤在後
LINE_RUN_RE = re.compile(r"[_＿\-－—–‐]{3,}")
_LINE_ONLY_RE = re.compile(r"^[\s　_＿\-－—–‐]+$")      # 只含底線／虛線與空白（另須含 ≥ 3 個連續線條字元）
_LINE_THEN_LABEL_RE = re.compile(r"^[\s　]*(?P<line>[_＿\-－—–‐]{3,})[\s　]+(?P<label>[^_＿\-－—–‐\s][^_＿]*?)[\s　]*$")
_COLUMN_SPLIT_RE = re.compile(r"\t+|[ ]{3,}|　{2,}")
LABEL_BELOW_MAX = 12


def scan_label_below(text: str, next_text: str | None) -> list[InlineHit]:
    """I7：
    (a) 整段只有底線／虛線，下一段是標籤（多欄時以 tab 或大段空白分欄，依序配對），例如簽名線下方的「Person Making Request」；
    (b) 段首是底線、後面接標籤，例如「________ Pastor’s Signature」。"""
    if _LINE_ONLY_RE.match(text) and LINE_RUN_RE.search(text):
        if not next_text or is_blank(next_text) or LINE_RUN_RE.search(next_text):
            return []
        labels = [clean_label(t) for t in _COLUMN_SPLIT_RE.split(next_text.strip())]
        labels = [l for l in labels if l]
        if not labels or any(label_length(l) > LABEL_BELOW_MAX for l in labels):
            return []
        runs = list(LINE_RUN_RE.finditer(text))
        if len(labels) == 1:
            runs = runs[:1]
        return [InlineHit("I7", (m.start(), m.end()), l) for m, l in zip(runs, labels)]
    m = _LINE_THEN_LABEL_RE.match(text)
    if m:
        label = clean_label(m.group("label"))
        if label and label_length(label) <= LABEL_BELOW_MAX:
            return [InlineHit("I7", (m.start("line"), m.end("line")), label)]
    return []


def detect_in_paragraph(doc: Document, block: int, p: Paragraph,
                        checkbox_label_max_len: int = 30, label_below: bool = True) -> list[FieldCandidate]:
    """label_below=False：I7（底線在前、標籤在後）停用。"""
    vt = virtual_text(p)
    prev_label = None
    if block > 0 and isinstance(doc.blocks[block - 1], Paragraph):
        t = clean_label(doc.blocks[block - 1].text)
        if t and label_length(t) <= LABEL_MAX:
            prev_label = t
    hits = scan_inline(vt.text, checkbox_label_max_len)
    had_hits = bool(hits)
    # 有勾選框：選擇題、單一勾選框、選項附帶的填寫區由 choice_rules 判斷（和表格儲存格相同）
    has_marks = any(ch in CHECK_MARKS for ch in vt.text)
    if has_marks:
        hits = [h for h in hits if h.rule not in CHOICE_RULES]
    # 繪製底線（BlankSpan）若未被 I1 等規則涵蓋：左側同一行的文字即為標籤（例如 Excel 的「申請人」＋下框線）
    for bi in range(len(p.blank_spans)):
        vpos = [v for v, x in enumerate(vt.inserted) if x == bi]
        if not vpos or any(h.span[0] <= vpos[0] < h.span[1] for h in hits):
            continue
        label = _label_from_prefix(vt.text[:vpos[0]])
        if label:
            hits.append(InlineHit("I1", (vpos[0], vpos[-1] + 1), label))
    if not hits and not had_hits and label_below:
        nxt_block = doc.blocks[block + 1] if block + 1 < len(doc.blocks) else None
        hits = scan_label_below(vt.text, nxt_block.text if isinstance(nxt_block, Paragraph) else None)
    if not hits and not had_hits:
        ph = scan_prompt(vt.text)
        if ph is not None:
            # 下一個區塊不是有文字的段落（例如接著表格或空行）→ 高信心；否則可能只是段落標題
            nxt = doc.blocks[block + 1] if block + 1 < len(doc.blocks) else None
            ph.confidence = "low" if isinstance(nxt, Paragraph) and not is_blank(nxt.text) else "high"
            # 下一段也是「標籤：」（一連串的填寫列）、且標籤短 → 高信心
            if (ph.confidence == "low" and ph.label and label_length(ph.label) <= PROMPT_SHORT_MAX
                    and next_is_prompt(nxt.text)):
                ph.confidence = "high"
            hits.append(ph)
    hits.sort(key=lambda h: h.span)
    out: list[tuple[InlineHit, FieldCandidate]] = []
    for hit in hits:
        label = hit.label or (prev_label if hit.rule in ("I2", "I4") else None)
        loc = Location(node=p.path, span=vt.map_span(hit.span), page=p.page,
                       bbox=_paragraph_bbox(p, vt, hit.span))
        out.append((hit, _to_candidate(hit, label or DEFAULT_LABELS[hit.rule], loc, "inline")))
    _finalize_i5(out)
    cands = [c for _, c in out]
    if has_marks:
        def locate(_pi: int, span: tuple[int, int]) -> Location:
            return Location(node=p.path, span=vt.map_span(span), page=p.page, bbox=_paragraph_bbox(p, vt, span))

        res = detect_choices(
            [vt.text], locate, _make_candidate, has_question=False, left_label=None,
            prev_label=lambda _pi: prev_label, label_fallback=_label_from_prefix, default_label=DEFAULT_LABELS,
            checkbox_label_max_len=checkbox_label_max_len)
        cands = attach_to_options(cands, res) + res.candidates
    return cands
