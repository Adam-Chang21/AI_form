"""① 儲存格分類（規格 5.2）。

類別：
- blank  ：is_blank(text) 為真
- inline ：含行內填寫樣式（底線、□、年月日），由行內規則處理
- title  ：合併後橫跨整列寬度且非空白，或長度 > label_max_len 的說明文字；不參與欄位偵測
- static ：純數字（例如明細表的項次 1、2、3）；不參與欄位偵測
- label  ：其他非空白、長度 ≤ label_max_len 的文字（可能以冒號結尾）
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from ..ir import Cell, Table
from ..text_utils import CHECK_MARKS, clean_label, is_blank, is_number, label_length, normalize_marks, split_at_colon

CellClass = Literal["blank", "label", "inline", "title", "static"]

UNDERLINE_RE = re.compile(r"[_＿]{2,}")
MARK_RE = re.compile(f"[{CHECK_MARKS}]")
# 年月日之間至少要有一個填寫空間，避免把「出生年月日」這類標籤當成日期填寫區
DATE_RE = re.compile(r"[\s_＿]*年[\s_＿]*月[\s_＿]*日")
SLASH_DATE_RE = re.compile(r"[\s_＿]+/[\s_＿]+/[\s_＿]*")

# I1：標籤＋冒號＋底線或空白（行尾的冒號＋空白也算）。標籤字元不含空白、標點、括號與勾選符號。
_MARKS = re.escape(CHECK_MARKS)
LABEL_CHARS = rf"[^：:\s_＿，,。；;、()（）{_MARKS}]"
I1_RE = re.compile(rf"(?P<label>{LABEL_CHARS}{{1,12}})\s*[：:]"
                   rf"(?:\s*(?P<blank>[_＿]{{2,}}|　{{2,}}|\s{{3,}})|(?P<tail>[ 　\t]+)$)")


def i1_blank_span(m: re.Match) -> tuple[int, int]:
    g = "blank" if m.group("blank") is not None else "tail"
    return m.start(g), m.end(g)


def find_dates(text: str) -> list[re.Match]:
    out = []
    for m in DATE_RE.finditer(text):
        s = m.group(0)
        lead = len(s) - len(s.lstrip(" \t　_＿"))
        inner = s[lead:]
        if lead > 0 or re.search(r"[\s_＿]", inner):
            out.append(m)
    for m in SLASH_DATE_RE.finditer(text):
        if re.search(r"[\s_＿]", m.group(0)[-1:] or "") or m.end() == len(text):
            out.append(m)
    return sorted(out, key=lambda m: m.start())


# ---- 斜線分隔的選項（「Faculty / Library / Admin /」「Yes / No」「Accept / Reject」）----
_SLASH_PAIRS = [{"yes", "no"}, {"y", "n"}, {"accept", "reject"}, {"accepted", "rejected"}, {"approve", "reject"},
                {"approved", "rejected"}, {"approved", "denied"}, {"pass", "fail"}, {"male", "female"},
                {"on", "off"}, {"true", "false"}, {"是", "否"}, {"有", "無"}, {"需", "不需"}, {"同意", "不同意"},
                {"合格", "不合格"}, {"男", "女"}]
_OPT_BLANK_RE = re.compile(r"^(?P<opt>.*?)\s*[：:]?\s*(?P<blank>[_＿]{2,})\s*$")
SLASH_OPTION_MAX = 3


@dataclass
class SlashOptions:
    label_span: tuple[int, int] | None          # 題目文字（冒號前）
    span: tuple[int, int]                       # 選項區段
    options: list[str]
    other_blank: tuple[int, int] | None = None  # 最後一項的填寫區（「Yearly /____」「Others : ____」）
    other_name: str = "其他"


def find_slash_options(text: str) -> SlashOptions | None:
    """以斜線分隔的選項。為避免把「Requestor’s Signature / Date」「Admin / Date」這類標籤當成選項，
    每個選項都要很短（≤ 3），且需為常見的對立詞（Yes / No、是/否），或斜線前後有空白且符合其一：
    結尾有斜線、最後一項是填寫區、≥ 3 項。"""
    if "/" not in text and "／" not in text:
        return None
    m = re.search(r"[：:]", text)
    body_start = 0
    label_span = None
    if m and not re.search(r"[/／]", text[:m.start()]):
        if not text[:m.start()].strip():
            return None
        label_span, body_start = (0, m.start()), m.end()
    segs = [(s.start() + body_start, s.end() + body_start) for s in re.finditer(r"[^/／]+", text[body_start:])]
    trailing = text.rstrip().endswith(("/", "／"))
    options: list[str] = []
    first = last = None
    other_blank, other_name = None, "其他"
    for i, (a, b) in enumerate(segs):
        seg = text[a:b]
        if not seg.strip():
            continue
        bm = _OPT_BLANK_RE.match(seg)
        if bm:
            if i != len(segs) - 1:
                return None
            other_blank = (a + bm.start("blank"), a + bm.end("blank"))
            opt = bm.group("opt").strip()
            if opt:
                options.append(opt)
                other_name = opt
            first = a if first is None else first
            last = other_blank[1]
            continue
        opt = seg.strip()
        # 選項不含冒號、底線（「UM.C/625/1/HIR/ _____ or …」是預填格式），且要有文字（純數字不是選項）
        if re.search(r"[：:_＿]", opt) or not re.search(r"[A-Za-z㐀-鿿]", opt) \
                or label_length(clean_label(opt)) > SLASH_OPTION_MAX:
            return None
        options.append(opt)
        first = a + (len(seg) - len(seg.lstrip())) if first is None else first
        last = a + len(seg.rstrip())
    if len(options) + (other_blank is not None and other_name == "其他") < 2 or first is None:
        return None
    spaced = bool(re.search(r"\s[/／]|[/／]\s", text[body_start:]))
    vocab = {o.lower() for o in options} in _SLASH_PAIRS
    # 「Department/Office: ____」「Company/Organization Name____」斜線前後沒有空白 → 是一個標籤裡的「或」，不是選項
    if not (vocab or (spaced and (trailing or other_blank or len(options) >= 3))):
        return None
    return SlashOptions(label_span, (first, last), options, other_blank, other_name)


def has_inline_pattern(text: str) -> bool:
    return bool(UNDERLINE_RE.search(text) or MARK_RE.search(text) or find_dates(text)
                or any(find_slash_options(line) for line in text.split("\n")))


_BRACKET_NOTE_RE = re.compile(r"^[（(\[][^）)\]]*[）)\]]$")


def _has_filled_value(text: str) -> bool:
    """單段文字「標籤: 內容」且冒號後已有實際內容（不是括號說明）→ 值已填好的固定資訊，
    例如「Email: purchasing@…」「Fax: 402-…」「Ship to: Jehovah Missionary Baptist Church」。"""
    if "\n" in text.strip() or I1_RE.search(text):     # 「軟體變更：    零件變更：」是一連串填寫區
        return False
    parts = split_at_colon(text)
    if parts is None:
        return False
    before, after = parts[0].strip(), parts[1].strip()
    return bool(before) and bool(after) and not _BRACKET_NOTE_RE.match(after)


def classify_text(text: str, label_max_len: int = 12) -> CellClass:
    text = normalize_marks(text)
    if is_blank(text):
        return "blank"
    if has_inline_pattern(text):
        return "inline"
    if is_number(text):
        return "static"
    if _has_filled_value(text):
        return "title"
    if label_length(clean_label(text)) > label_max_len:
        # 長文字中含「標籤：＋空白」（例如「軟體變更：    零件變更：    」）→ 由行內規則處理
        return "inline" if I1_RE.search(text) else "title"
    if len(I1_RE.findall(text)) >= 2:
        return "inline"
    m = I1_RE.search(text)
    if m and m.group("blank") is not None and text[m.end():].strip():
        return "inline"                      # 「Assigned to:      Date:」：填寫區後還有其他標籤
    return "label"


TITLE_SIZE_RATIO = 1.4


def classify_cell(table: Table, cell: Cell, label_max_len: int = 12, size_median: float | None = None,
                  bordered: bool = False) -> CellClass:
    cls = classify_text(cell.text, label_max_len)
    if cls == "blank" and cell.nested:
        return "static"              # 裝著巢狀表格的格子不是空白格（巢狀表格另外偵測）
    # Excel：工作表有用框線時，完全沒有框線的空白格是留白或間隔欄，不是填寫格
    #（351 份標準答案中，Excel 規則對到的填寫格 239 個只有 1 個沒有框線；沒有框線的目標格 158 個中 157 個是多抓）
    if cls == "blank" and bordered and cell.borders == "":
        return "static"
    if cls == "label" and table.n_cols > 1 and cell.colspan >= table.n_cols:
        return "title"
    # 字級明顯大於表格內一般文字、且沒有冒號 → 表單標題（「FOR INFORMATION」18pt，標籤為 12pt）
    if (cls == "label" and size_median and cell.font_size and cell.font_size >= size_median * TITLE_SIZE_RATIO
            and not re.search(r"[：:]", cell.text)):
        return "title"
    return cls


def _size_median(table: Table) -> float | None:
    sizes = sorted(c.font_size for c in table.cells if c.font_size and c.text.strip())
    return sizes[len(sizes) // 2] if sizes else None


def classify_table(table: Table, label_max_len: int = 12) -> dict[tuple[int, int], CellClass]:
    med = _size_median(table)
    bordered = any(c.borders for c in table.cells)
    return {(c.row, c.col): classify_cell(table, c, label_max_len, med, bordered) for c in table.cells}
