"""④ 型別推斷（規格 5.5）：依標籤關鍵字推斷。

沒有簽名型別：簽名、蓋章、核准這類簽核欄是要寫人名或簽字的地方，型別是文字。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

DATE_KEYWORDS = ("日期", "時間", "期間", "起日", "迄日", "生日")
NUMBER_KEYWORDS = ("金額", "費用", "單價", "數量", "天數", "時數", "合計", "總計", "小計", "人數")
# 以「日」結尾的名詞，例如收受日、到職日、生效日（排除「每日」「平日」這類非日期用語）
DATE_SUFFIX_RE = re.compile(r"(?<![每平假節當])[^\s\d]日$")
# 簽核欄的關鍵字：型別是文字（寫人名或簽字），命中時不標示「型別不確定」
SIGNATURE_KEYWORDS = ("簽章", "簽名", "簽核", "核章", "蓋章")
FORMAT_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("電話", "手機"), "phone"),
    (("email", "信箱"), "email"),
    (("身分證", "身份證"), "tw_id"),
)
# 明確屬於文字欄位的常見標籤；命中時不標示「型別不確定」
TEXT_KEYWORDS = ("姓名", "名稱", "地址", "部門", "單位", "職稱", "事由", "原因", "說明", "備註",
                 "意見", "項目", "內容", "編號", "帳號", "代理人", "申請人", "用途", "目的", "地點")


# 英文關鍵字（以詞為單位比對，不分大小寫）
EN_SIGNATURE_RE = re.compile(r"\b(sign(ed|ature|s)?|sign[- ]?off|approv\w*|authori[sz]\w*|stamp)\b", re.I)
EN_DATE_RE = re.compile(r"\b(date|dob|deadline)\b", re.I)
# 「Number」單獨出現多為編號（PO Number）→ 文字；「Number of …」才是數量
EN_NUMBER_RE = re.compile(r"\b(amount|qty|quantity|total|subtotal|price|cost|tax|shipping|freight|fee|fees|"
                          r"hours|minimum|maximum|count|number of|no\. of)\b", re.I)
EN_FORMAT = ((re.compile(r"\b(phone|telephone|tel|fax|mobile|cell)\b", re.I), "phone"),
             (re.compile(r"\be-?mail\b", re.I), "email"))
EN_TEXT_RE = re.compile(r"\b(name|address|dept|department|title|description|details|remarks?|comments?|reasons?|"
                        r"location|company|organization|vendor|supplier|project|attn|attention|purpose|subject|"
                        r"no|number|id|ref|reference)\b|#", re.I)


@dataclass
class TypeGuess:
    type: str
    format_hint: str | None = None
    uncertain: bool = False


def infer_type(label: str) -> TypeGuess:
    text = label.strip()
    low = text.lower()
    # 英文：標籤以日期或數量開頭時看開頭的詞（「Date of Approval」是日期、「Total Approved Petty Cash」是數字）；
    # 其餘含簽核詞的標籤優先於日期（「Requestor’s Signature / Date」「Finance Approval / Date」是簽核欄，型別是文字）
    if EN_DATE_RE.match(text):
        return TypeGuess("date")
    if EN_NUMBER_RE.match(text):
        return TypeGuess("number")
    if EN_SIGNATURE_RE.search(text):
        return TypeGuess("text")
    if EN_DATE_RE.search(text):
        return TypeGuess("date")
    if EN_NUMBER_RE.search(text):
        return TypeGuess("number")
    for rx, hint in EN_FORMAT:
        if rx.search(text):
            return TypeGuess("text", format_hint=hint)
    if any(k in text for k in DATE_KEYWORDS) or DATE_SUFFIX_RE.search(text):
        return TypeGuess("date")
    if any(k in text for k in NUMBER_KEYWORDS):
        return TypeGuess("number")
    if any(k in text for k in SIGNATURE_KEYWORDS):
        return TypeGuess("text")
    # 「主管」「核准」若未接「意見」也是簽核欄
    if re.search(r"(主管|核准)(?!.*意見)", text):
        return TypeGuess("text")
    for keys, hint in FORMAT_KEYWORDS:
        if any(k in low for k in keys):
            return TypeGuess("text", format_hint=hint)
    if any(k in text for k in TEXT_KEYWORDS):
        return TypeGuess("text")
    if EN_TEXT_RE.search(text):
        return TypeGuess("text")
    return TypeGuess("text", uncertain=True)
