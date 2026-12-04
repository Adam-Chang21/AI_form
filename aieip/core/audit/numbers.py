"""把表單上的金額、比率轉成數字。Word 擷取出來常帶單位，例如「3,200,000 元」「NT$3,200,000」「３％」。"""
from __future__ import annotations

import re
import unicodedata

_UNITS = ["新台幣", "新臺幣", "NT$", "NTD", "TWD", "US$", "USD", "$", "元整", "元", "%"]
_NUM = re.compile(r"-?\d+(\.\d+)?")


def to_number(v) -> float:
    """轉不出來就丟 ValueError。"""
    if isinstance(v, bool):
        raise ValueError(f"不是數字：{v}")
    if isinstance(v, (int, float)):
        return float(v)
    s = unicodedata.normalize("NFKC", str(v)).replace(",", "").replace(" ", "")
    for u in _UNITS:
        s = s.replace(u, "")
    if not _NUM.fullmatch(s):
        raise ValueError(f"不是數字：{v}")
    return float(s)
