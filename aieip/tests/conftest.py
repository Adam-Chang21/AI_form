from __future__ import annotations

from pathlib import Path

import pytest

from aieip.core.ir import Cell, Document, Paragraph, Table
from aieip.tests.unit import generate

UNIT_DIR = Path(__file__).resolve().parent / "unit"


@pytest.fixture(scope="session")
def fixtures() -> dict[str, Path]:
    """產生全部單元測試資料（每次測試階段重新產生），回傳 {檔名: 路徑}；無法產生者不列入。"""
    done = generate.generate_all(UNIT_DIR)
    return {name: UNIT_DIR / name for name, ok in done.items() if ok}


@pytest.fixture
def fx(fixtures):
    def get(name: str) -> Path:
        if name not in fixtures:
            pytest.skip(f"無法產生測試資料 {name}（缺少字型）")
        return fixtures[name]
    return get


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
    return Table(index=index, n_rows=len(rows), n_cols=max(len(r) for r in rows), cells=cells, **kw)


def make_doc(*blocks, fmt: str = "docx", **kw) -> Document:
    out = []
    for i, b in enumerate(blocks):
        if isinstance(b, str):
            b = Paragraph(index=i, text=b)
        else:
            b.index = i
        out.append(b)
    return Document(source_format=fmt, blocks=out, **kw)
