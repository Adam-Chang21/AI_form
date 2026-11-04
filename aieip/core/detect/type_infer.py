"""④ 型別推斷（規格 5.5）：依標籤關鍵字推斷。"""
from __future__ import annotations

import re
from dataclasses import dataclass

DATE_KEYWORDS = ("日期", "時間", "期間", "起日", "迄日", "生日")
NUMBER_KEYWORDS = ("金額", "費用", "單價", "數量", "天數", "時數", "合計", "總計", "小計", "人數")
SIGNATURE_KEYWORDS = ("簽章", "簽名", "簽核", "核章", "蓋章")
FORMAT_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("電話", "手機"), "phone"),
    (("email", "信箱"), "email"),
    (("身分證", "身份證"), "tw_id"),
)
# 明確屬於文字欄位的常見標籤；命中時不標示「型別不確定」
TEXT_KEYWORDS = ("姓名", "名稱", "地址", "部門", "單位", "職稱", "事由", "原因", "說明", "備註",
                 "意見", "項目", "內容", "編號", "帳號", "代理人", "申請人", "用途", "目的", "地點")


@dataclass
class TypeGuess:
    type: str
    format_hint: str | None = None
    uncertain: bool = False


def infer_type(label: str) -> TypeGuess:
    text = label.strip()
    low = text.lower()
    if any(k in text for k in DATE_KEYWORDS):
        return TypeGuess("date")
    if any(k in text for k in NUMBER_KEYWORDS):
        return TypeGuess("number")
    if any(k in text for k in SIGNATURE_KEYWORDS):
        return TypeGuess("signature")
    # 「主管」「核准」若未接「意見」也歸為簽章
    if re.search(r"(主管|核准)(?!.*意見)", text):
        return TypeGuess("signature")
    for keys, hint in FORMAT_KEYWORDS:
        if any(k in low for k in keys):
            return TypeGuess("text", format_hint=hint)
    if any(k in text for k in TEXT_KEYWORDS):
        return TypeGuess("text")
    return TypeGuess("text", uncertain=True)
