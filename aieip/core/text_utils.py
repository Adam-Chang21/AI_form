"""文字正規化與空白判定。

原則：原始文字保留在 IR 中；正規化結果只用於判斷，不回寫，避免預覽失真。
"""
from __future__ import annotations

import re

COLONS = "：:"
FULL_COLON = "："
# 視為「填寫區」的字元：空白、全形空白、底線、點、刪節號
BLANK_CHARS = " \t\r\n　 _＿．.…‥·"
# 選項／核取方塊符號
CHECK_MARKS = "□☐○☑☒"
BOX_MARKS = "□☐☑☒"

_CJK = r"⺀-鿿豈-﫿＀-￯"
_CJK_SPACE_RE = re.compile(rf"(?<=[{_CJK}])[\s　]+(?=[{_CJK}])")
_WS_RE = re.compile(r"[\s　]+")
_NUMBER_RE = re.compile(r"^[+-]?[\d,，]*\.?\d+%?$")


def unify_colons(text: str) -> str:
    return text.replace(":", FULL_COLON)


def normalize(text: str) -> str:
    """統一全形與半形冒號、去除頭尾空白（含全形空白）。"""
    return unify_colons(text).strip(" \t\r\n　 ")


def is_blank(text: str | None) -> bool:
    """去除空白、全形空白、底線、點、… 後為空字串，即視為空白（填寫區）。"""
    if not text:
        return True
    return text.strip(BLANK_CHARS) == ""


def compact(text: str) -> str:
    """去除中文字之間的空白（例如「姓　　名」→「姓名」），其他連續空白縮成一個。"""
    text = _CJK_SPACE_RE.sub("", text)
    return _WS_RE.sub(" ", text).strip()


def clean_label(text: str) -> str:
    """把儲存格或段落中的標籤文字整理成顯示用標籤：
    去除換行、中文字間空白、頭尾的冒號、底線與空白。"""
    t = normalize(text.replace("\n", " "))
    t = compact(t)
    t = t.strip(BLANK_CHARS + COLONS + "（(）)[]【】")
    t = t.rstrip("：:")
    return t.strip()


def label_length(text: str) -> int:
    return len(clean_label(text))


def is_number(text: str) -> bool:
    return bool(_NUMBER_RE.match(compact(normalize(text)).replace(" ", "")))


def has_colon(text: str) -> bool:
    return any(c in text for c in COLONS)


def split_at_colon(text: str) -> tuple[str, str] | None:
    """以第一個冒號切開，回傳 (冒號前, 冒號後)；沒有冒號時回傳 None。"""
    m = re.search(r"[：:]", text)
    if not m:
        return None
    return text[: m.start()], text[m.end():]


def is_pua(ch: str) -> bool:
    return len(ch) == 1 and 0xE000 <= ord(ch) <= 0xF8FF
