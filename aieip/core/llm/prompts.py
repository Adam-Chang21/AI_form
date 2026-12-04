"""提示詞（docs/llm_design.md 第 4 節）。每次修改都要把 PROMPT_VERSION 加 1，並重跑 `evaluate --llm`。

第 3 版（2026-12-03）：改用 2026-11-28 輸入方式實驗選出的問法（docs/experiments/2026-11-28-input-methods/），
和實驗的提示詞逐字相同（aieip/tests/test_llm_flow.py 對照實驗紀錄檢查）：
- 都是先寫理由、再回答；文字給位置說明（要判斷的位置、標籤在哪一格、四周的格子）和同一欄往上的標題。
- 規則不確定的欄位：只問「屬於哪一種區塊」，另外給標籤那一列的各格；區塊到結果由程式對應（review.py）。
- 能不能複選：先說明選項彼此的關係，再回答 yes 或 no。
- 勾選矩陣：沿用第 2 版（只給文字、只回答 yes 或 no），先說明關係的問法在標準答案上錯誤合併較多。
- 附圖時（image=True）加一行說明附圖；圖由 images.py 產生。
型別不問（實驗中選出的「文字／數字／日期」在標準答案上改錯多於改對，見 docs/experiments/2026-12-03-production-flow/）。
第 2 版（只給文字、只回答 yes／no）留在 aieip/tools/legacy_prompts.py，給舊實驗程式對照用。
"""
from __future__ import annotations

from ..ir import Document
from ..models import FieldCandidate
from .context import chain_lines, label_row, position

PROMPT_VERSION = 3

BLOCKS = ["基本資料", "選擇題", "簽核欄", "明細表", "說明文字", "標題", "不適用"]
NOFIELD_BLOCKS = frozenset({"說明文字", "標題", "不適用"})
# 規則不確定的候選，區塊是這兩種時才改為啟用。簽核欄、明細表在標準答案上多半是簽核格裡的小字或表格裡的一行，
# 不是單獨的欄位（2026-12-03 評估：簽核欄 找回 3、多抓 15；明細表 找回 0、多抓 13），所以維持不啟用、只加註。
FIELD_BLOCKS = frozenset({"基本資料", "選擇題"})
BLOCK_LIST = "、".join(BLOCKS)
BLOCK_DEFS = ("區塊說明：基本資料＝填表人填寫的一般資料（姓名、日期、金額、事由、說明內容等），包括標題後面留了空白要寫內容的段落；"
              "選擇題＝從印好的選項中勾選；"
              "簽核欄＝一排職稱或單位名稱、下方留空白格，依流程由各關卡的人簽名或蓋章（包括申請人在簽核欄簽名）；"
              "明細表＝有欄標題、要逐列填寫多筆資料的表格；"
              "說明文字＝注意事項、附註、規定等整段給人閱讀的文字，後面沒有留空要填；"
              "標題＝表單名稱或欄位標題本身；"
              "不適用＝這一格本身預先畫了對角斜線（提示詞會寫「這一格預先畫了一條對角斜線」）；"
              "旁邊或下方格子印的「/」字元不算。")
IMAGE_NOTE = "附圖是範本上這個位置附近的放大畫面（左右較寬，上方多留了幾列），這個位置在畫面中央偏下。"

_YN = {"type": "string", "enum": ["yes", "no"]}


def _schema(reason: str, answer: dict) -> dict:
    return {"type": "object", "properties": {reason: {"type": "string"}, "answer": answer},
            "required": [reason, "answer"]}


BLOCK_SCHEMA = _schema("reason", {"type": "string", "enum": BLOCKS})
RELATION_SCHEMA = _schema("purpose", _YN)
YES_NO = {"type": "object", "properties": {"answer": _YN}, "required": ["answer"]}


def prompt_label(c) -> str:
    """題目中的標籤：上層標籤與欄位標籤以「－」連接（和實驗題目的寫法相同，例如「收件者－公司名稱」）。"""
    return "－".join([*(p.label for p in c.parents), c.label])


def _join(head: str, image: bool, body: list[str]) -> str:
    return "\n".join([head, *([IMAGE_NOTE] if image else []), *body])


def block_prompt(doc: Document, c: FieldCandidate, diags: dict, image: bool) -> str:
    """規則不確定的欄位：這一格屬於哪一種區塊（實驗第 12 輪「區塊＋標籤那一列」）。"""
    pos = position(doc, c, diags)
    head = (f"表單範本中，{pos['subject']}屬於表單的哪一種區塊？"
            "先在 reason 寫你根據什麼判斷（標籤、上層標題、同一排的其他格子、圖上的線條或斜線），"
            f"再在 answer 從下列區塊選一個：{BLOCK_LIST}。\n" + BLOCK_DEFS)
    body = pos["lines"] + chain_lines(doc, c, prompt_label(c))
    row = label_row(doc, c)
    if row:
        body.append("標籤所在的那一列，由左到右各格寫著：" + "、".join(f"「{x}」" for x in row))
    return _join(head, image, body)


def multiple_prompt(doc: Document, c: FieldCandidate, diags: dict, image: bool) -> str:
    """能不能複選：先說明選項彼此的關係，再回答（實驗第 2、3、13 輪）。"""
    opts = "".join(f"「{o}」" for o in c.options)
    label = prompt_label(c)
    head = (f"表單範本中，「{label}」這一題的選項有{opts}。"
            "先在 purpose 說明這些選項彼此的關係（是同一件事的不同答案、只會有一個成立，還是可以同時成立的不同項目），"
            "再在 answer 回答：這些選項可以同時勾選多個嗎？（yes 或 no）")
    return _join(head, image, position(doc, c, diags)["lines"] + chain_lines(doc, c, label))


def matrix_prompt(headers: list[str]) -> str:
    """勾選矩陣：沿用第 2 版（只給文字、只回答 yes 或 no）。2026-12-03 在標準答案上，先說明關係的問法錯誤合併 8 列，第 2 版 0 列。"""
    q = "".join(f"「{h}」" for h in headers)
    return f"表格的一列中，欄標題{q}下方各有一個空白格。這些空白格是同一題的選項（只能勾一個）嗎？只回答 yes 或 no。"
