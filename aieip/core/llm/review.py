"""【LLM-H2】規則結果的語意審查（docs/llm_design.md 第 4 節）。

問法來自 2026-11-28 輸入方式實驗（prompts.py 第 3 版）：每題先寫理由再回答，程式只採用答案，理由寫進備註給覆核的人看。
模型不會產生位置、標籤或選項：
① 勾選矩陣：二維表格同一列有 2 個以上空白格時，問是不是同一題的選項（第 2 版問法，只給文字、只回答 yes／no）→ 是就合併成一個選擇欄位。
② 規則不確定的欄位（低信心候選）：問這一格屬於哪一種區塊；基本資料、選擇題 → 改為啟用；其他區塊 → 維持不啟用並加註
   （簽核欄、明細表在標準答案上多半是簽核格裡的小字或表格裡的一行，見 prompts.FIELD_BLOCKS）。
③ 能不能複選：規則判定的選擇題，先說明選項彼此的關係，再回答能不能同時勾選多個 → 和規則結果不同時改掉，並加註。
型別不問：2026-12-03 在標準答案上試過「型別不確定的文字欄位問文字、數字、日期」，31 份範本改對 9、改錯 12，所以不採用
（docs/experiments/2026-12-03-production-flow/）。
有附圖來源（images）時，每題附上位置附近的放大圖（images.py）；沒有時只給文字。
單題回應格式錯誤時保留該題的規則結果；連不上、逾時或超過整體時限則拋出 LLMUnavailableError（AI 階段不可略過）。
"""
from __future__ import annotations

import logging
import re
import time
from collections import defaultdict
from typing import Callable

from ..ir import Document
from ..models import FieldCandidate
from .client import LLMClient, LLMUnavailableError
from .context import diag_cells
from .prompts import (BLOCK_SCHEMA, FIELD_BLOCKS, NOFIELD_BLOCKS, RELATION_SCHEMA, YES_NO, block_prompt, matrix_prompt,
                      multiple_prompt)

log = logging.getLogger(__name__)

NOTE_AI_KEEP = "AI 判斷屬於「{block}」，是欄位（規則不確定），已改為啟用。依據：{reason}"
NOTE_AI_DROP = "AI 判斷屬於「{block}」，可能不是欄位。依據：{reason}"
NOTE_AI_UNSURE = "AI 判斷屬於「{block}」，可能不是單獨的欄位（例如簽核格裡的小字、表格裡的一行），維持不啟用。依據：{reason}"
NOTE_AI_MERGE = "AI 合併勾選矩陣：{cells}"
NOTE_AI_MULTIPLE = "AI 判斷可複選，已改為可複選。依據：{reason}"
NOTE_AI_SINGLE = "AI 判斷不可複選，已改為單選。依據：{reason}"

# 進度回報：(目前在做什麼, 已問完的題數, 總題數)。總題數在勾選矩陣合併後會重新計算一次
Progress = Callable[[str, int, int], None]

# 圖的來源：給一組候選（勾選矩陣是同一列的幾格，其他是一格），回傳位置附近的放大圖（PNG），沒有圖時回傳 None
ImageSource = Callable[[list[FieldCandidate]], "bytes | None"]


class _Budget:
    def __init__(self, seconds: float):
        self.seconds = seconds
        self.deadline = time.monotonic() + seconds

    def check(self) -> None:
        if time.monotonic() >= self.deadline:
            raise LLMUnavailableError(f"AI 判斷超過整體時限（{self.seconds:g} 秒），請確認 GPU 沒有被其他程式占用")


class _Asker:
    """一題一個請求；附圖來源有圖時附上，提示詞也跟著加上附圖說明（和實驗相同）。"""

    def __init__(self, doc: Document, client: LLMClient, budget: _Budget, source: bytes | None,
                 images: ImageSource | None, progress: Progress | None = None):
        self.doc, self.client, self.budget, self.images = doc, client, budget, images
        self.diags = diag_cells(source, doc.source_format)
        self.progress = progress
        self.stage, self.done, self.total = "", 0, 0

    def report(self, text: str | None = None) -> None:
        if self.progress:
            self.progress(text or self.stage, self.done, self.total)

    def __call__(self, cells: list[FieldCandidate], build: Callable[[bool], str], schema: dict,
                 use_image: bool = True) -> dict | None:
        self.budget.check()
        img = None
        if self.images and use_image:
            if not getattr(self.images, "ready", True):     # 第一次要圖：Word 範本要先匯出畫面，需要一點時間
                self.report("產生範本畫面（用 Word 匯出 PDF）")
            img = self.images(cells)
        self.report()
        try:
            return self.client.ask(build(img is not None), schema, image=img)
        finally:
            self.done += 1
            self.report()


def review(doc: Document, cands: list[FieldCandidate], client: LLMClient, total_timeout_s: float = 300,
           source: bytes | None = None, images: ImageSource | None = None,
           progress: Progress | None = None) -> list[FieldCandidate]:
    """source：範本原檔（讀 Word 表格的對角斜線）；images：附圖來源（省略時只給文字）；
    progress：每問一題前後回報進度（介面顯示用）。"""
    ask = _Asker(doc, client, _Budget(total_timeout_s), source, images, progress)
    ask.stage = "AI 判斷：勾選矩陣是否為同一題"
    ask.total = len(_matrix_groups(cands)) + _count_rest(cands)
    ask.report()
    out = merge_matrices(doc, cands, ask)
    ask.total = ask.done + _count_rest(out)          # 合併後欄位數改變，重新計算剩下的題數
    ask.stage = "AI 判斷：規則不確定的欄位"
    review_low_confidence(doc, out, ask)
    ask.stage = "AI 判斷：選擇題能不能複選"
    review_multiple(doc, out, ask)
    ask.report("AI 判斷完成")
    return out


def _count_rest(cands: list[FieldCandidate]) -> int:
    return sum(_ask_low(c) for c in cands) + sum(_ask_multiple(c) for c in cands)


def _reason(out: dict) -> str:
    return re.sub(r"\s+", " ", str(out.get("reason") or out.get("purpose") or "")).strip() or "（沒有寫）"


# ---------------------------------------------------------------- ① 勾選矩陣

_RC_RE = re.compile(r"R(\d+)/C(\d+)$")


def _rc(c: FieldCandidate) -> str:
    m = _RC_RE.search(c.location.node or "")
    return f"R{m[1]}C{m[2]}" if m else (c.location.node or "")


def merge_matrices(doc: Document, cands: list[FieldCandidate], ask: _Asker) -> list[FieldCandidate]:
    """二維表格（T5）：同一列的欄位上層相同（列標籤是群組），欄位標籤就是欄標題。"""
    merged: dict[int, FieldCandidate] = {}       # id(第一個) → 合併後的欄位
    removed: set[int] = set()
    for group in _matrix_groups(cands):
        headers = [c.label for c in group]
        out = ask(group, lambda img, h=headers: matrix_prompt(h), YES_NO, use_image=False)
        if out is None or out["answer"] != "yes":
            continue
        first = group[0]
        row = first.parents[-1]
        cells = "、".join(f"{h}＝{_rc(c)}" for h, c in zip(headers, group))
        # 合併後列標籤成為這個選擇題的標籤，欄標題成為選項
        m = first.model_copy(deep=True, update={
            "label": row.label, "parents": first.parents[:-1], "label_node": row.node,
            "type": "choice", "type_uncertain": False, "format_hint": None,
            "options": headers, "multiple": False, "note": None,
            "confidence": "high" if all(c.confidence == "high" for c in group) else "low"})
        m.add_note(NOTE_AI_MERGE.format(cells=cells))
        merged[id(first)] = m
        removed.update(id(c) for c in group[1:])
    return [merged.get(id(c), c) for c in cands if id(c) not in removed]


def _matrix_groups(cands: list[FieldCandidate]) -> list[list[FieldCandidate]]:
    """要問的勾選矩陣列：同一列（上層相同）有 2 個以上 T5 空白格。"""
    rows: dict[tuple, list[FieldCandidate]] = defaultdict(list)
    for c in cands:
        if c.detected_by == "T5" and c.type != "choice" and c.parents:
            rows[tuple((p.label, p.node) for p in c.parents)].append(c)
    return [g for g in rows.values() if len(g) >= 2]


# ---------------------------------------------------------------- ② 低信心候選

def _ask_low(c: FieldCandidate) -> bool:
    return c.confidence == "low" and c.location.node is not None


def review_low_confidence(doc: Document, cands: list[FieldCandidate], ask: _Asker) -> None:
    for c in [c for c in cands if _ask_low(c)]:     # 先選好再問：問完會改 confidence
        out = ask([c], lambda img, c=c: block_prompt(doc, c, ask.diags, img), BLOCK_SCHEMA)
        if out is None:
            continue
        block = out["answer"]
        if block in FIELD_BLOCKS:
            c.confidence = "high"
            c.add_note(NOTE_AI_KEEP.format(block=block, reason=_reason(out)))
        elif block in NOFIELD_BLOCKS:
            c.add_note(NOTE_AI_DROP.format(block=block, reason=_reason(out)))
        else:
            c.add_note(NOTE_AI_UNSURE.format(block=block, reason=_reason(out)))


# ---------------------------------------------------------------- ③ 能不能複選

def _ask_multiple(c: FieldCandidate) -> bool:
    return c.type == "choice" and c.detected_by != "T5" and len(c.options) >= 2 and c.location.node is not None


def review_multiple(doc: Document, cands: list[FieldCandidate], ask: _Asker) -> None:
    """規則判定的選擇題。勾選矩陣合併出來的欄位已由「只能勾一個」的問題決定，不再問。"""
    for c in [c for c in cands if _ask_multiple(c)]:
        out = ask([c], lambda img, c=c: multiple_prompt(doc, c, ask.diags, img), RELATION_SCHEMA)
        if out is None:
            continue
        yes = out["answer"] == "yes"
        if yes == c.multiple:
            continue
        c.multiple = yes
        c.add_note((NOTE_AI_MULTIPLE if yes else NOTE_AI_SINGLE).format(reason=_reason(out)))
