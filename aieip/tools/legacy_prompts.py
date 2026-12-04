"""第 2 版提示詞（2026-12-03 以前實際流程使用）：只給文字、只回答 yes／no。

實際流程已改用第 3 版（aieip/core/llm/prompts.py）；這裡保留給舊的實驗程式（aieip/tools/experiment.py、
docs/experiments/2026-11-27-ecn-prompts/run.py）和改流程前的對照（docs/experiments/2026-12-03-production-flow/）。

每類問題的問法由 2026-11-06 的實驗選出：
- 規則不確定的欄位、勾選矩陣：一次一問・二元輸出（只回答 yes 或 no）。
- 能不能複選：一次一問・格式化輸出（answer 加上選項清單）。只回答 yes 或 no 時改錯 1 題，格式化輸出改錯 0 題。
  程式只採用 answer，選項清單不採用。
"""
from __future__ import annotations

from aieip.core.ir import Cell, Document, Paragraph
from aieip.core.llm.prompts import prompt_label  # noqa: F401  舊程式從這裡匯入
from aieip.core.models import Location

PROMPT_VERSION = 2

_ANSWER = {"type": "string", "enum": ["yes", "no"]}
YES_NO = {"type": "object", "properties": {"answer": _ANSWER}, "required": ["answer"]}
YES_NO_OPTIONS = {"type": "object",
                  "properties": {"answer": _ANSWER, "options": {"type": "array", "items": {"type": "string"}}},
                  "required": ["answer", "options"]}


def _cell_text(c: Cell | None) -> str:
    if c is None:
        return "（無）"
    return " / ".join(p.strip() for p in c.paragraphs if p.strip()) or "（空白）"


def context(doc: Document, loc: Location) -> tuple[str, str]:
    """（所在文字, 鄰近文字）。儲存格：右邊一格＋下面一格；段落：下一段（有文字的段落或表格）。"""
    w = doc.where(loc.node)
    if w is None:
        return "（無）", "右邊一格：（無）；下面一格：（無）"
    if w.cell is not None and w.table is not None:
        c, t = w.cell, w.table
        return _cell_text(c), f"右邊一格：{_cell_text(t.right_of(c))}；下面一格：{_cell_text(t.below(c))}"
    b = w.node
    bi = doc.block_index(b)
    nxt = doc.blocks[bi + 1] if bi is not None and bi + 1 < len(doc.blocks) else None
    n = nxt.text.strip() if isinstance(nxt, Paragraph) else "（表格或無）"
    return b.text.strip(), f"下一段：{n or '（空白段落）'}"


def keep_prompt(doc: Document, label: str, loc: Location) -> str:
    own, near = context(doc, loc)
    return (f"表單範本中，「{label}」這個位置是要讓人填寫的欄位嗎？只回答 yes 或 no。\n"
            f"所在文字：{own}\n{near}")


def matrix_prompt(headers: list[str]) -> str:
    q = "".join(f"「{h}」" for h in headers)
    return f"表格的一列中，欄標題{q}下方各有一個空白格。這些空白格是同一題的選項（只能勾一個）嗎？只回答 yes 或 no。"


def multiple_prompt(doc: Document, label: str, options: list[str], loc: Location) -> str:
    own, near = context(doc, loc)
    q = "".join(f"「{o}」" for o in options)
    return (f"表單範本中，「{label}」這一題的選項有{q}。這些選項可以同時勾選多個嗎？"
            f"以 JSON 回答：answer（yes 或 no）、options（選項清單）。\n"
            f"所在文字：{own}\n{near}")
