"""Document IR：把 Word、Excel、PDF 統一轉成「表格、儲存格、段落、文字」的共同結構。"""
from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field, PrivateAttr

BBox = tuple[float, float, float, float]   # (x0, top, x1, bottom)，單位為 PDF point


class Cell(BaseModel):
    row: int                 # 0 起算，以展開後的格線為準
    col: int
    rowspan: int = 1
    colspan: int = 1
    text: str = ""           # 原始文字（保留換行）
    paragraphs: list[str] = []   # 儲存格內的段落，供行內偵測使用
    bbox: BBox | None = None     # PDF 專用
    nested: bool = False         # Word：儲存格含巢狀表格（文字已併入）

    @property
    def last_row(self) -> int:
        return self.row + self.rowspan - 1

    @property
    def last_col(self) -> int:
        return self.col + self.colspan - 1


class Table(BaseModel):
    kind: Literal["table"] = "table"
    index: int               # 文件中第幾個區塊
    n_rows: int
    n_cols: int
    cells: list[Cell]        # 只存每個合併區域的左上角儲存格
    sheet_name: str | None = None   # Excel 專用
    page: int | None = None         # PDF 專用，0 起算
    bbox: BBox | None = None        # PDF 專用
    repeated_header: bool = False   # PDF 專用：第一列為上一頁表格重複出現的表頭

    _grid: dict[tuple[int, int], Cell] | None = PrivateAttr(default=None)

    def _build_grid(self) -> dict[tuple[int, int], Cell]:
        grid: dict[tuple[int, int], Cell] = {}
        for c in self.cells:
            for r in range(c.row, c.row + c.rowspan):
                for k in range(c.col, c.col + c.colspan):
                    grid.setdefault((r, k), c)
        return grid

    def invalidate(self) -> None:
        self._grid = None

    def cell_at(self, row: int, col: int) -> Cell | None:
        """回傳涵蓋 (row, col) 的儲存格（處理合併）；超出範圍或無儲存格時回傳 None。"""
        if self._grid is None:
            self._grid = self._build_grid()
        return self._grid.get((row, col))

    def right_of(self, cell: Cell) -> Cell | None:
        """右鄰儲存格（跳過本身的合併延伸）。"""
        return self.cell_at(cell.row, cell.col + cell.colspan)

    def left_of(self, cell: Cell) -> Cell | None:
        return self.cell_at(cell.row, cell.col - 1) if cell.col > 0 else None

    def below(self, cell: Cell) -> Cell | None:
        """下方儲存格（跳過本身的合併延伸）。"""
        return self.cell_at(cell.row + cell.rowspan, cell.col)

    def above(self, cell: Cell) -> Cell | None:
        return self.cell_at(cell.row - 1, cell.col) if cell.row > 0 else None

    def row_cells(self, row: int) -> list[Cell]:
        """起點位於指定列的儲存格，依欄排序。"""
        return sorted((c for c in self.cells if c.row == row), key=lambda c: c.col)


class BlankSpan(BaseModel):          # PDF 中以線條繪製的填寫區
    char_offset: int                 # 插入在段落文字的第幾個字元
    bbox: BBox


class Paragraph(BaseModel):
    kind: Literal["paragraph"] = "paragraph"
    index: int
    text: str
    page: int | None = None         # PDF 專用
    bbox: BBox | None = None        # PDF 專用
    blank_spans: list[BlankSpan] = []   # PDF 專用，見規格 4.4.4
    char_x: list[tuple[float, float]] = []   # PDF 專用：text 中每個字元的 (x0, x1)，供計算行內欄位的 bbox


Block = Annotated[Union[Table, Paragraph], Field(discriminator="kind")]


class Document(BaseModel):
    source_format: Literal["docx", "xlsx", "pdf"]
    blocks: list[Block]
    warnings: list[str] = []         # 解析時的注意事項，顯示在覆核介面
    page_sizes: list[tuple[float, float]] = []   # PDF 專用：每頁 (寬, 高)

    # ---- 編號輔助：顯示用的表格／段落序號（1 起算） ----
    def table_number(self, block_index: int) -> int:
        n = 0
        for i, b in enumerate(self.blocks):
            if isinstance(b, Table):
                n += 1
            if i == block_index:
                return n
        raise IndexError(block_index)

    def paragraph_number(self, block_index: int) -> int:
        n = 0
        for i, b in enumerate(self.blocks):
            if isinstance(b, Paragraph):
                n += 1
            if i == block_index:
                return n
        raise IndexError(block_index)

    def tables(self) -> list[Table]:
        return [b for b in self.blocks if isinstance(b, Table)]

    def paragraphs(self) -> list[Paragraph]:
        return [b for b in self.blocks if isinstance(b, Paragraph)]
