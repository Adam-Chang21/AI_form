"""符號字型（Wingdings 等）字元對照表。

Office 以符號字型插入的方框，在 PDF 文字層中會被讀成私有區字元（U+F0xx），
在 Word XML 中則可能是 `w:sym w:char="F0A8"` 或一般碼位（例如 U+00A8）配上符號字型。
本模組依「字型名稱 + 字元」轉成一般 Unicode 符號。

實際碼位需以實際文件確認後補齊；判斷時一律同時參考字型名稱，避免誤轉一般字型中的私有區字元。
"""
from __future__ import annotations

import re

UNCHECKED = "□"
CHECKED = "☑"
CIRCLE = "○"

# 字型（正規化後名稱） → {碼位: 轉換後字元}
SYMBOL_MAP: dict[str, dict[int, str]] = {
    "wingdings": {
        0xF0A8: UNCHECKED,   # ◻ medium white square
        0xF06F: UNCHECKED,   # o → □
        0xF071: UNCHECKED,   # q → ❑
        0xF070: UNCHECKED,   # p → ◻（部分版本）
        0xF0FE: CHECKED,     # ☑
        0xF0FD: CHECKED,     # ☒（已勾選，以 ☑ 表示）
        0xF078: CHECKED,     # x → ☒
        0xF0A1: CIRCLE,      # ○
    },
    "wingdings2": {
        0xF0A3: UNCHECKED,
        0xF02A: UNCHECKED,
        0xF052: CHECKED,
        0xF054: CHECKED,
        0xF051: CHECKED,
        0xF099: CIRCLE,
    },
    "wingdings3": {},
    "webdings": {
        0xF063: UNCHECKED,
        0xF061: CHECKED,
    },
    "symbol": {
        0xF0B7: "•",
    },
}

_SUBSET_RE = re.compile(r"^[A-Z]{6}\+")


def normalize_font_name(fontname: str | None) -> str:
    """'ABCDEF+Wingdings-Regular' → 'wingdings'；'Wingdings 2' → 'wingdings2'。"""
    if not fontname:
        return ""
    name = _SUBSET_RE.sub("", fontname)
    name = name.split(",")[0]
    name = re.sub(r"[-_](regular|bold|italic|bolditalic)$", "", name, flags=re.I)
    return re.sub(r"[\s\-_]", "", name).lower()


def is_symbol_font(fontname: str | None) -> bool:
    return normalize_font_name(fontname) in SYMBOL_MAP


def convert_char(ch: str, fontname: str | None) -> str | None:
    """若 ch 是符號字型中已知的方框／圓圈，回傳轉換後的字元，否則回傳 None。"""
    font = normalize_font_name(fontname)
    table = SYMBOL_MAP.get(font)
    if table is None or len(ch) != 1:
        return None
    code = ord(ch)
    if code < 0x100:          # 符號字型的一般碼位對應到 U+F0xx
        code += 0xF000
    return table.get(code)


def convert_sym(font: str | None, char_hex: str | None) -> str | None:
    """Word `w:sym` 元素：w:font 與 w:char（16 進位，例如 'F0A8' 或 '00A8'）。"""
    if not char_hex:
        return None
    try:
        code = int(char_hex, 16)
    except ValueError:
        return None
    return convert_char(chr(code), font)


def convert_text(text: str, fontname: str | None) -> str:
    """把一段符號字型文字逐字轉換；無法轉換的字元保留原樣。"""
    if not is_symbol_font(fontname):
        return text
    return "".join(convert_char(c, fontname) or c for c in text)


def is_known_symbol(ch: str, fontname: str | None) -> bool:
    return convert_char(ch, fontname) is not None
