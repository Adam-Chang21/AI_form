from __future__ import annotations

import pytest

from aieip.core.ir import Cell, Document, Paragraph, Table


# ---------------------------------------------------------------- 以程式組合 IR

def make_table(rows: list[list[str | None]], merges: list[tuple[int, int, int, int]] = (),
               index: int = 0, **kw) -> Table:
    """rows：每列文字；None 表示被合併的延伸格。merges：(row, col, rowspan, colspan)。"""
    spans = {(r, c): (rs, cs) for r, c, rs, cs in merges}
    covered = set()
    for (r, c), (rs, cs) in spans.items():
        for a in range(r, r + rs):
            for b in range(c, c + cs):
                if (a, b) != (r, c):
                    covered.add((a, b))
    cells = []
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            if (r, c) in covered:
                continue
            rs, cs = spans.get((r, c), (1, 1))
            t = text or ""
            cells.append(Cell(row=r, col=c, rowspan=rs, colspan=cs, text=t, paragraphs=t.split("\n")))
    return Table(n_rows=len(rows), n_cols=max(len(r) for r in rows), cells=cells, **kw)


def make_doc(*blocks, fmt: str = "docx", **kw) -> Document:
    out = [Paragraph(text=b) if isinstance(b, str) else b for b in blocks]
    return Document(source_format=fmt, children=out, **kw)


def all_rules_config() -> dict:
    """設定檔中停用的規則（detect.disabled_rules）全部啟用：測試停用規則本身，以及需要它們產生欄位的測試。"""
    from aieip.core.config import get_config
    cfg = get_config()
    cfg.setdefault("detect", {})["disabled_rules"] = []
    return cfg
