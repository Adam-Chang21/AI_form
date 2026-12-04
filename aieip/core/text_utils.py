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


_BRACKET_BOX_RE = re.compile(r"\[[ \t 　]{1,6}\]")
_ALT_BOX_CHARS = "⁭"          # 部分範本以 U+206D 顯示勾選框（符號字型轉存後的字元）


def normalize_marks(text: str) -> str:
    """其他寫法的勾選框換成「□」，長度不變（位置仍對應原文）：「[   ]」→「□   」、U+206D →「□」。
    只用於規則判斷，不回寫 IR。"""
    if "[" in text:
        text = _BRACKET_BOX_RE.sub(lambda m: "□" + " " * (len(m.group(0)) - 1), text)
    for ch in _ALT_BOX_CHARS:
        text = text.replace(ch, "□")
    return text


_TOKEN_RE = re.compile(rf"[^\s　{_CJK}]+")
_CJK_CHAR_RE = re.compile(rf"[{_CJK}]")
_ALNUM_RE = re.compile(r"[A-Za-z0-9]")


def label_length(text: str) -> int:
    """標籤長度（判斷是否為標籤用），讓中文與英文標籤共用同一個上限：
    - 中日韓文字：每字算 1（與原本的字數相同）
    - 含英數字的詞（以空白或中文字分隔）：1 + 字元數 // 5，例如 Date = 1、Purchase = 2、Description = 3
    - 只有符號的片段（「/」「(」「←」）：每個字元算 1
    例：「Purchase Order No」= 5、「Received Date」= 3、「成品/在製品/物料料號」= 11。"""
    n = len(_CJK_CHAR_RE.findall(text))
    for tok in _TOKEN_RE.findall(_CJK_CHAR_RE.sub(" ", text)):
        n += 1 + len(tok) // 5 if _ALNUM_RE.search(tok) else len(tok)
    return n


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


OPEN_BRACKETS = "（([【"
CLOSE_BRACKETS = "）)]】"
_PAIR = dict(zip(CLOSE_BRACKETS, OPEN_BRACKETS))
_EDGE = BLANK_CHARS + COLONS + "?？"
# 開頭的項目編號：(A)、（一）、( L)、一、、1.、1、、A.
_ENUM_RE = re.compile(r"^(?:[（(]\s*[A-Za-z0-9０-９一二三四五六七八九十]{1,3}\s*[）)]"
                      r"|[一二三四五六七八九十]{1,3}[、.．]"
                      r"|[0-9０-９]{1,2}[、.．)）](?![0-9])"
                      r"|[A-Za-z][.．、](?![A-Za-z0-9]))\s*")


def _balanced(t: str) -> bool:
    depth = 0
    for ch in t:
        if ch in OPEN_BRACKETS:
            depth += 1
        elif ch in CLOSE_BRACKETS:
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _strip_brackets(t: str) -> str:
    """去除頭尾「不成對」的括號；成對的括號保留（例如「BOM(助理)」）。整段被括號包住時去掉外層。"""
    while t:
        if t[0] in OPEN_BRACKETS and t[-1] in CLOSE_BRACKETS and _PAIR[t[-1]] == t[0] \
                and _balanced(t[1:-1]):
            t = t[1:-1].strip(_EDGE)
        elif t[-1] in CLOSE_BRACKETS and not _balanced(t):
            t = t[:-1].strip(_EDGE)
        elif t[0] in OPEN_BRACKETS and not _balanced(t):
            t = t[1:].strip(_EDGE)
        else:
            break
    return t


def strip_enumerator(text: str) -> str:
    """去除開頭的項目編號，例如「(A)受文者」→「受文者」、「一、變更項目」→「變更項目」。
    去除後若為空字串（整段就是編號），保留原文。"""
    out = _ENUM_RE.sub("", text, count=1)
    return out if out.strip() else text


def clean_label(text: str) -> str:
    """把儲存格或段落中的標籤文字整理成顯示用標籤：
    去除換行、中文字間空白、開頭的項目編號、頭尾的冒號、問號、底線、空白與不成對的括號。"""
    t = normalize(text.replace("\n", " "))
    t = compact(t)
    t = t.strip(_EDGE)
    t = strip_enumerator(t).strip(_EDGE)
    t = _strip_brackets(t)
    return t.strip()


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
