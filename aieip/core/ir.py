"""Document IR：把 Word、Excel、PDF 統一轉成文件樹。

樹的結構：
    文件 →（Excel：工作表；PDF：頁）→ 表格 → 列 → 儲存格 →（段落｜巢狀表格）；表格外是段落。

每個節點有路徑（path），從 1 起算，同種類的兄弟節點各自編號，例如：
    Word：T1/R2/C3/P2（第 1 個表格第 2 列第 3 欄的第 2 段）、P5（表格外第 5 段，空白段落也算）
    巢狀表格：T1/R2/C3/T1/R1/C2/P1
    Excel：S1/T1/R2/C3；PDF：G1/T1/R2/C3/P1、G1/P4
欄（C）是合併後起點儲存格的格線欄號；列（R）是格線列號。位置（models.Location.node）就是路徑。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Annotated, Any, Iterator, Literal, Union

from pydantic import BaseModel, Field, PrivateAttr, model_validator

BBox = tuple[float, float, float, float]   # (x0, top, x1, bottom)，單位為 PDF point


class BlankSpan(BaseModel):          # PDF 中以線條繪製的填寫區
    char_offset: int                 # 插入在段落文字的第幾個字元
    bbox: BBox


class Paragraph(BaseModel):
    kind: Literal["paragraph"] = "paragraph"
    text: str = ""
    page: int | None = None         # PDF 專用，0 起算
    bbox: BBox | None = None        # PDF 專用
    blank_spans: list[BlankSpan] = []   # PDF 專用，見規格 4.4.4
    char_x: list[tuple[float, float]] = []   # PDF 專用：text 中每個字元的 (x0, x1)，供計算行內欄位的 bbox
    path: str = ""

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data: Any) -> Any:
        if isinstance(data, dict) and "index" in data:
            data = {k: v for k, v in data.items() if k != "index"}
        return data


class Cell(BaseModel):
    """儲存格：只存合併區域左上角的起點儲存格。子節點是段落與巢狀表格（依文件順序）。"""
    kind: Literal["cell"] = "cell"
    row: int                 # 0 起算，以展開後的格線為準
    col: int
    rowspan: int = 1
    colspan: int = 1
    children: list[Annotated[Union[Paragraph, "Table"], Field(discriminator="kind")]] = []
    bbox: BBox | None = None     # PDF 專用
    font_size: float | None = None   # Word：儲存格內有文字的 run 中，明確設定的最大字級（pt）；未設定為 None
    width: float | None = None       # Excel：所跨各欄的欄寬合計（Excel 欄寬單位，約等於字元數）
    borders: str | None = None       # Excel：有框線的邊（L、R、T、B 的組合，合併格取外框）
    path: str = ""

    @model_validator(mode="before")
    @classmethod
    def _from_text(cls, data: Any) -> Any:
        """也接受 text= 或 paragraphs=（文字清單），轉成段落子節點。"""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        paras = data.pop("paragraphs", None)
        text = data.pop("text", None)
        for k in ("nested", "trailing_blank"):
            data.pop(k, None)
        if "children" not in data:
            if paras is None:
                paras = (text or "").split("\n")
            data["children"] = [Paragraph(text=p) for p in (paras or [""])]
        return data

    # ---- 段落 ----
    def paragraph_nodes(self) -> list[Paragraph]:
        return [c for c in self.children if isinstance(c, Paragraph)]

    def _trimmed(self) -> tuple[list[str], int]:
        paras = [p.text for p in self.paragraph_nodes()]
        trailing = 0
        while len(paras) > 1 and paras[-1].strip() == "":
            paras.pop()
            trailing += 1
        return paras or [""], trailing

    @property
    def paragraphs(self) -> list[str]:
        """段落文字；和 Word 一樣去掉尾端的空段落（至少保留一段）。第 i 段的路徑是 {path}/P{i+1}。"""
        return self._trimmed()[0]

    @property
    def trailing_blank(self) -> int:
        """尾端被去掉的空段落數（最後一段之後仍有填寫空間）。"""
        return self._trimmed()[1]

    @property
    def text(self) -> str:
        return "\n".join(self.paragraphs)

    @property
    def nested(self) -> bool:
        return any(isinstance(c, Table) for c in self.children)

    def tables(self) -> list["Table"]:
        return [c for c in self.children if isinstance(c, Table)]

    def paragraph_path(self, i: int) -> str:
        return f"{self.path}/P{i + 1}"

    @property
    def last_row(self) -> int:
        return self.row + self.rowspan - 1

    @property
    def last_col(self) -> int:
        return self.col + self.colspan - 1


class Row(BaseModel):
    kind: Literal["row"] = "row"
    row: int                         # 0 起算
    height: float | None = None      # Word：設定的列高（pt，w:trHeight）；未設定為 None
    cells: list[Cell] = []           # 起點位於這一列的儲存格，依欄排序
    path: str = ""


class Table(BaseModel):
    kind: Literal["table"] = "table"
    n_rows: int
    n_cols: int
    rows: list[Row] = []
    page: int | None = None         # PDF 專用，0 起算
    bbox: BBox | None = None        # PDF 專用
    repeated_header: bool = False   # PDF 專用：第一列為上一頁表格重複出現的表頭
    sheet_name: str | None = None   # Excel 專用：所在工作表名稱
    path: str = ""

    _grid: dict[tuple[int, int], Cell] | None = PrivateAttr(default=None)

    @model_validator(mode="before")
    @classmethod
    def _from_cells(cls, data: Any) -> Any:
        """也接受 cells=（平的儲存格清單）與 row_heights=，依列分組。"""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        data.pop("index", None)
        cells = data.pop("cells", None)
        heights = data.pop("row_heights", None) or []
        if "rows" not in data:
            n = int(data.get("n_rows", 0))
            rows = [Row(row=r, height=heights[r] if r < len(heights) else None) for r in range(n)]
            for c in cells or []:
                c = c if isinstance(c, Cell) else Cell.model_validate(c)
                while c.row >= len(rows):
                    rows.append(Row(row=len(rows)))
                rows[c.row].cells.append(c)
            for r in rows:
                r.cells.sort(key=lambda c: c.col)
            data["rows"] = rows
        return data

    @property
    def cells(self) -> list[Cell]:
        """所有起點儲存格，依列、欄排序。"""
        return [c for r in self.rows for c in r.cells]

    @property
    def row_heights(self) -> list[float | None]:
        return [r.height for r in self.rows]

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
        return list(self.rows[row].cells) if 0 <= row < len(self.rows) else []


class Sheet(BaseModel):
    """Excel 工作表。"""
    kind: Literal["sheet"] = "sheet"
    name: str
    children: list[Table] = []
    path: str = ""


class Page(BaseModel):
    """PDF 頁。"""
    kind: Literal["page"] = "page"
    number: int                      # 0 起算
    children: list[Annotated[Union[Table, Paragraph], Field(discriminator="kind")]] = []
    path: str = ""


Cell.model_rebuild()
TopNode = Annotated[Union[Table, Paragraph, Sheet, Page], Field(discriminator="kind")]
Node = Union[Table, Paragraph, Sheet, Page, Row, Cell]

_PREFIX = {"table": "T", "paragraph": "P", "sheet": "S", "page": "G"}


@dataclass
class Where:
    """路徑所在的位置。"""
    node: Any                         # 路徑指到的節點
    block: "Table | Paragraph | None"   # 所在的頂層內容區塊（Document.blocks 之一）
    table: "Table | None" = None      # 所在的表格（巢狀時為最內層）
    cell: Cell | None = None          # 所在的儲存格
    paragraph: int | None = None      # 儲存格內第幾段（0 起算，對應 cell.paragraphs）
    page: int | None = None           # PDF：頁（0 起算）


class Document(BaseModel):
    source_format: Literal["docx", "xlsx", "pdf"]
    children: list[TopNode] = []
    warnings: list[str] = []         # 解析時的注意事項，顯示在覆核介面
    page_sizes: list[tuple[float, float]] = []   # PDF 專用：每頁 (寬, 高)

    _index: dict[str, Any] = PrivateAttr(default_factory=dict)
    _parent: dict[int, Any] = PrivateAttr(default_factory=dict)
    _blocks: list = PrivateAttr(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data: Any) -> Any:
        """也接受 blocks=（平的表格與段落清單）。"""
        if isinstance(data, dict) and "blocks" in data and "children" not in data:
            data = dict(data)
            data["children"] = data.pop("blocks")
        return data

    @model_validator(mode="after")
    def _assign_paths(self):
        self.reindex()
        return self

    # ---------------------------------------------------------------- 路徑
    def reindex(self) -> None:
        """重新編路徑、建立索引。解析器組好樹之後自動呼叫；之後改動樹時要再呼叫。"""
        self._index, self._parent = {}, {}

        def number(children, base: str, parent) -> None:
            counts: dict[str, int] = {}
            for ch in children:
                pre = _PREFIX[ch.kind]
                counts[pre] = counts.get(pre, 0) + 1
                visit(ch, f"{base}{pre}{counts[pre]}", parent)

        def visit(node, path: str, parent) -> None:
            node.path = path
            self._index[path] = node
            self._parent[id(node)] = parent
            if isinstance(node, Table):
                node.invalidate()
                for r in node.rows:
                    r.path = f"{path}/R{r.row + 1}"
                    self._index[r.path] = r
                    self._parent[id(r)] = node
                    for c in r.cells:
                        c.path = f"{r.path}/C{c.col + 1}"
                        self._index[c.path] = c
                        self._parent[id(c)] = r
                        number(c.children, c.path + "/", c)
            elif isinstance(node, (Sheet, Page)):
                number(node.children, path + "/", node)

        number(self.children, "", None)
        self._blocks = [b for b in self._iter_blocks()]

    def _iter_blocks(self) -> Iterator["Table | Paragraph"]:
        for ch in self.children:
            items = ch.children if isinstance(ch, (Sheet, Page)) else [ch]
            for b in items:
                if isinstance(b, Paragraph) and b.text.strip() == "":
                    continue
                yield b

    @property
    def blocks(self) -> list["Table | Paragraph"]:
        """頂層的內容區塊（表格與有文字的段落），依文件順序；工作表、頁攤平，空白段落略過。"""
        return self._blocks

    def resolve(self, path: str | None) -> Any:
        """由路徑找節點；找不到回傳 None。"""
        return self._index.get(path) if path else None

    def parent_of(self, node) -> Any:
        return self._parent.get(id(node))

    def where(self, path: str | None) -> Where | None:
        """路徑所在的表格、儲存格、段落與頂層區塊。"""
        node = self.resolve(path)
        if node is None:
            return None
        w = Where(node=node, block=None)
        chain = []
        n = node
        while n is not None:
            chain.append(n)
            n = self.parent_of(n)
        for n in chain:                      # 由內往外
            if isinstance(n, Cell) and w.cell is None:
                w.cell = n
            if isinstance(n, Table) and w.table is None:
                w.table = n
            if isinstance(n, Page) and w.page is None:
                w.page = n.number
        top = next((n for n in reversed(chain) if not isinstance(n, (Sheet, Page))), None)
        w.block = top if isinstance(top, (Table, Paragraph)) else None
        if isinstance(node, Paragraph) and w.cell is not None and self.parent_of(node) is w.cell:
            w.paragraph = w.cell.paragraph_nodes().index(node)
        if w.page is None:
            w.page = getattr(w.block, "page", None)
        return w

    def block_index(self, block) -> int | None:
        for i, b in enumerate(self._blocks):
            if b is block:
                return i
        return None

    def order_key(self, path: str | None) -> tuple:
        """文件順序的排序鍵：先比頂層區塊的順序，再比區塊內的路徑。"""
        w = self.where(path)
        if w is None or w.block is None:
            return (len(self._blocks),)
        bi = self.block_index(w.block)
        inner = path[len(w.block.path):] if path else ""
        return (bi if bi is not None else len(self._blocks), *path_key(inner))

    # ---------------------------------------------------------------- 走訪
    def tables(self) -> list[Table]:
        """所有表格，含巢狀表格（外層在前）。"""
        out: list[Table] = []

        def walk(t: Table) -> None:
            out.append(t)
            for c in t.cells:
                for sub in c.tables():
                    walk(sub)

        for b in self._blocks:
            if isinstance(b, Table):
                walk(b)
        return out

    def paragraphs(self) -> list[Paragraph]:
        return [b for b in self._blocks if isinstance(b, Paragraph)]


# ---------------------------------------------------------------- 路徑的排序與顯示

_SEG = re.compile(r"([A-Z])(\d+)")
_ORDER = {"S": 0, "G": 0, "T": 1, "P": 1, "R": 2, "C": 3}


def path_key(path: str | None) -> tuple:
    """排序用：依每一層的編號比較（同一層的表格與段落依路徑字串無法比出文件順序，見 Document.order_key）。"""
    if not path:
        return ()
    out: list[int] = []
    for m in _SEG.finditer(path):
        out += [int(m[2]), _ORDER.get(m[1], 9)]
    return tuple(out)


def describe_path(path: str | None) -> str:
    """路徑的顯示文字，例如「表格 1 第 2 列第 3 欄 第 2 段」「段落 5」「工作表 1 表格 1 …」「第 1 頁 段落 4」。"""
    if not path:
        return "（未指定）"
    words = {"S": "工作表 {}", "G": "第 {} 頁", "T": "表格 {}", "R": "第 {} 列", "C": "第 {} 欄", "P": "第 {} 段"}
    segs = path.split("/")
    out = []
    for i, s in enumerate(segs):
        m = _SEG.fullmatch(s)
        if not m:
            out.append(s)
            continue
        k, n = m[1], m[2]
        if k == "P" and (i == 0 or segs[i - 1][0] in "SG"):
            out.append(f"段落 {n}")
        else:
            out.append(words[k].format(n))
    return " ".join(out).replace("列 第", "列第")
