"""偵測結果與 Form Schema 共用的資料模型（規格 5.8）。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from .ir import BBox

FieldType = Literal["text", "number", "date", "choice", "checkbox", "detail_table"]
FIELD_TYPES: tuple[str, ...] = ("text", "number", "date", "choice", "checkbox", "detail_table")
NodeType = Literal["text", "number", "date", "choice", "checkbox", "detail_table", "group"]
NODE_TYPES: tuple[str, ...] = (*FIELD_TYPES, "group")     # 欄位樹的節點型別：欄位型別加上群組
FORMAT_HINTS: tuple[str, ...] = ("phone", "email", "tw_id")
Confidence = Literal["high", "low"]

# 偵測依據的顯示文字
RULE_NAMES = {
    "T1": "T1：標籤右側空白格",
    "T2": "T2：標籤下方空白格",
    "T3": "T3：明細表",
    "T4": "T4：標籤與填寫區在同一格",
    "T5": "T5：二維表格（列標籤×欄標題）",
    "T6": "T6：標籤上方空白格（填寫區在上、標籤在下）",
    "T7": "T7：預留文字（範本的示範文字）",
    "T8": "T8：勾選格在選項左側（題目｜□｜選項｜□｜選項）",
    "T9": "T9：分組列左側的勾選格",
    "T10": "T10：列標題＋格內小標題",
    "I1": "I1：標籤＋底線或空白",
    "I2": "I2：勾選選項",
    "I3": "I3：單一核取方塊",
    "I4": "I4：日期",
    "I5": "I5：選項附帶的填寫區（其他：____）",
    "I6": "I6：冒號結尾的提示句",
    "I7": "I7：底線在上一段、標籤在下一段",
    "manual": "手動新增",
}


class Location(BaseModel):
    """填寫位置：文件樹的路徑（見 ir.py），加上段落內的字元區段；PDF 另記錄頁與範圍。"""
    node: str | None = None            # 文件樹路徑，例如 T1/R2/C3（整格）、T1/R2/C3/P2（格內第 2 段）、P5（表格外段落）
    span: tuple[int, int] | None = None    # 行內樣式在段落中的字元區段
    page: int | None = None            # PDF 專用，0 起算
    bbox: BBox | None = None           # PDF 專用，填寫區在頁面上的範圍；PDF 手動框選的區域可以沒有 node


class Parent(BaseModel):
    """偵測出的上層節點（群組）：例如上層標題「收件者」、二維表格的列標籤「SOP」。"""
    label: str
    node: str | None = None            # 上層標籤所在的位置（可省略）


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
    children: list["FieldCandidate"] = []   # 子欄位：明細表的欄、選擇題「其他」的說明、日期的起迄
    parents: list[Parent] = []         # 上層節點（由外到內），組欄位樹時成為群組
    label_node: str | None = None      # 標籤文字所在的位置（標籤在另一格時，例如左側的標籤格）
    blank_rows: int | None = None      # 明細表：範本中的空白列數
    confidence: Confidence = "high"    # low：規則不確定是否為欄位（覆核時預設不啟用，之後交給 LLM 判斷）
    region: str | None = None          # 所屬區塊代號（見 detect/regions.py），供 LLM 以區塊為單位判斷

    def add_note(self, text: str) -> None:
        if not self.note:
            self.note = text
        elif text not in self.note:
            self.note = f"{self.note}；{text}"


FieldCandidate.model_rebuild()
