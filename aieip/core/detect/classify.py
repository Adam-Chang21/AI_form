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
from typing import Literal

from ..ir import Cell, Table
from ..text_utils import CHECK_MARKS, clean_label, is_blank, is_number

CellClass = Literal["blank", "label", "inline", "title", "static"]

UNDERLINE_RE = re.compile(r"[_＿]{2,}")
MARK_RE = re.compile(f"[{CHECK_MARKS}]")
# 年月日之間至少要有一個填寫空間，避免把「出生年月日」這類標籤當成日期填寫區
DATE_RE = re.compile(r"[\s_＿]*年[\s_＿]*月[\s_＿]*日")
SLASH_DATE_RE = re.compile(r"[\s_＿]+/[\s_＿]+/[\s_＿]*")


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


def has_inline_pattern(text: str) -> bool:
    return bool(UNDERLINE_RE.search(text) or MARK_RE.search(text) or find_dates(text))


def classify_text(text: str, label_max_len: int = 12) -> CellClass:
    if is_blank(text):
        return "blank"
    if has_inline_pattern(text):
        return "inline"
    if is_number(text):
        return "static"
    if len(clean_label(text)) > label_max_len:
        return "title"
    return "label"


def classify_cell(table: Table, cell: Cell, label_max_len: int = 12) -> CellClass:
    cls = classify_text(cell.text, label_max_len)
    if cls == "label" and table.n_cols > 1 and cell.colspan >= table.n_cols:
        return "title"
    return cls


def classify_table(table: Table, label_max_len: int = 12) -> dict[tuple[int, int], CellClass]:
    return {(c.row, c.col): classify_cell(table, c, label_max_len) for c in table.cells}
