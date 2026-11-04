"""偵測結果與 Form Schema 共用的資料模型（規格 5.8）。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from .ir import BBox

FieldType = Literal["text", "number", "date", "choice", "checkbox", "signature", "detail_table"]
FIELD_TYPES: tuple[str, ...] = ("text", "number", "date", "choice", "checkbox", "signature", "detail_table")
FORMAT_HINTS: tuple[str, ...] = ("phone", "email", "tw_id")

# 偵測依據的顯示文字
RULE_NAMES = {
    "T1": "T1：標籤右側空白格",
    "T2": "T2：標籤下方空白格",
    "T3": "T3：明細表",
    "T4": "T4：標籤與填寫區在同一格",
    "I1": "I1：標籤＋底線或空白",
    "I2": "I2：勾選選項",
    "I3": "I3：單一核取方塊",
    "I4": "I4：日期",
    "I5": "I5：其他（請說明）",
    "manual": "手動新增",
}


class Location(BaseModel):
    block: int | None = None           # Document.blocks 的索引；PDF 手動框選的區域可為 None
    row: int | None = None             # 表格才有
    col: int | None = None
    paragraph: int | None = None       # 儲存格內第幾段；表格外段落為 None（位置即 block）
    span: tuple[int, int] | None = None    # 行內樣式在段落中的字元區段
    page: int | None = None            # PDF 專用
    bbox: BBox | None = None           # PDF 專用，填寫區在頁面上的範圍


class Anchor(BaseModel):
    label_text: str
    direction: Literal["right", "below", "same_cell", "inline"]


class FieldCandidate(BaseModel):
    label: str
    type: FieldType = "text"
    type_uncertain: bool = False
    format_hint: str | None = None     # phone / email / tw_id
    options: list[str] = []
    multiple: bool = False
    location: Location
    anchor: Anchor | None = None
    detected_by: str                   # 規則代號，例如 "T1"
    note: str | None = None            # 例如「含巢狀表格，請人工確認」
    children: list["FieldCandidate"] = []   # 明細表子欄位
    blank_rows: int | None = None      # 明細表：範本中的空白列數

    def add_note(self, text: str) -> None:
        if not self.note:
            self.note = text
        elif text not in self.note:
            self.note = f"{self.note}；{text}"


FieldCandidate.model_rebuild()
