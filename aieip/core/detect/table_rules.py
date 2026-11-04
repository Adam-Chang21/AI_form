"""② 表格型規則（規格 5.3）：T3 → T1 → T4 → T2。已被前一條規則使用的儲存格不再重複使用。"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..ir import Cell, Table
from ..models import Anchor, FieldCandidate, Location
from ..text_utils import clean_label, is_blank, split_at_colon
from .classify import CellClass, classify_table
from .type_infer import infer_type


@dataclass
class TableContext:
    table: Table
    block: int
    classes: dict[tuple[int, int], CellClass]
    used: set[tuple[int, int]] = field(default_factory=set)
    header_rows: set[int] = field(default_factory=set)

    @classmethod
    def build(cls, table: Table, block: int, label_max_len: int = 12) -> "TableContext":
        ctx = cls(table=table, block=block, classes=classify_table(table, label_max_len))
        if table.repeated_header:
            # PDF 跨頁重複的表頭不重複偵測
            for c in table.row_cells(0):
                ctx.used.add((c.row, c.col))
            ctx.header_rows.add(0)
        return ctx

    def cls(self, cell: Cell | None) -> CellClass | None:
        return None if cell is None else self.classes.get((cell.row, cell.col))

    def is_used(self, cell: Cell) -> bool:
        return (cell.row, cell.col) in self.used

    def use(self, *cells: Cell) -> None:
        for c in cells:
            self.used.add((c.row, c.col))

    def location(self, cell: Cell, **kw) -> Location:
        return Location(block=self.block, row=cell.row, col=cell.col, page=self.table.page,
                        bbox=cell.bbox, **kw)


def _candidate(ctx: TableContext, label: str, target: Cell, rule: str, direction: str) -> FieldCandidate:
    return FieldCandidate(label=label, location=ctx.location(target), detected_by=rule,
                          anchor=Anchor(label_text=label, direction=direction))


# ---------------------------------------------------------------- T3 明細表

def rule_t3(ctx: TableContext, min_blank_rows: int = 2) -> list[FieldCandidate]:
    t = ctx.table
    out: list[FieldCandidate] = []
    for r in range(t.n_rows):
        if r in ctx.header_rows:
            continue
        # 找出該列中相鄰的 label 儲存格（≥ 2 個）
        runs: list[list[Cell]] = []
        cur: list[Cell] = []
        for c in t.row_cells(r):
            ok = ctx.cls(c) == "label" and not ctx.is_used(c)
            if ok and cur and c.col == cur[-1].col + cur[-1].colspan:
                cur.append(c)
            else:
                if len(cur) >= 2:
                    runs.append(cur)
                cur = [c] if ok else []
        if len(cur) >= 2:
            runs.append(cur)

        for run in runs:
            start = r + max(h.rowspan for h in run)
            blank_cols = set(range(len(run)))
            n = 0
            k = start
            data_cells: list[Cell] = []
            while k < t.n_rows:
                row_blank: set[int] = set()
                row_cells: list[Cell] = []
                ok = True
                for idx, h in enumerate(run):
                    c = t.cell_at(k, h.col)
                    if c is None or c.row != k or c.col != h.col or ctx.is_used(c):
                        ok = False
                        break
                    cls = ctx.cls(c)
                    if cls == "blank":
                        row_blank.add(idx)
                    elif cls != "static":         # 例如項次欄的 1、2、3
                        ok = False
                        break
                    row_cells.append(c)
                if not ok:
                    break
                new_blank = blank_cols & row_blank
                if len(new_blank) < 2:
                    break
                blank_cols = new_blank
                data_cells.extend(row_cells)
                n += 1
                k += 1
            if n < min_blank_rows:
                continue

            headers = [run[i] for i in sorted(blank_cols)]
            children = []
            for h in headers:
                label = clean_label(h.text)
                g = infer_type(label)
                first = t.cell_at(start, h.col)
                children.append(FieldCandidate(
                    label=label, type=g.type, format_hint=g.format_hint, type_uncertain=g.uncertain,
                    location=ctx.location(first), detected_by="T3",
                    anchor=Anchor(label_text=label, direction="below")))
            title = "明細表"
            above = t.cell_at(r - 1, run[0].col) if r > 0 else None
            if (above is not None and not ctx.is_used(above) and ctx.cls(above) in ("title", "label")
                    and above.col <= run[0].col and above.last_col >= run[-1].last_col):
                title = clean_label(above.text)[:20] or title
                ctx.use(above)
            first_cell = t.cell_at(start, headers[0].col)
            loc = ctx.location(first_cell)
            boxes = [c.bbox for c in data_cells if c.bbox is not None]
            if boxes:
                loc.bbox = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                            max(b[2] for b in boxes), max(b[3] for b in boxes))
            out.append(FieldCandidate(
                label=title, type="detail_table", location=loc, detected_by="T3",
                anchor=Anchor(label_text="、".join(c.label for c in children), direction="below"),
                children=children, blank_rows=n))
            ctx.use(*run, *data_cells)
            ctx.header_rows.add(r)
    return out


# ---------------------------------------------------------------- T1 標籤 → 右側空白

def rule_t1(ctx: TableContext) -> list[FieldCandidate]:
    out = []
    for c in sorted(ctx.table.cells, key=lambda c: (c.row, c.col)):
        if ctx.is_used(c) or ctx.cls(c) != "label":
            continue
        rt = ctx.table.right_of(c)
        if rt is None or ctx.is_used(rt) or ctx.cls(rt) != "blank":
            continue
        out.append(_candidate(ctx, clean_label(c.text), rt, "T1", "right"))
        ctx.use(c, rt)
    return out


# ---------------------------------------------------------------- T4 標籤與填寫區在同一格

def rule_t4(ctx: TableContext) -> list[FieldCandidate]:
    out = []
    for c in sorted(ctx.table.cells, key=lambda c: (c.row, c.col)):
        if ctx.is_used(c) or ctx.cls(c) != "label":
            continue
        parts = split_at_colon(c.text)
        if parts is None:
            continue
        before, after = parts
        if is_blank(before) or not is_blank(after):
            continue
        out.append(_candidate(ctx, clean_label(before), c, "T4", "same_cell"))
        ctx.use(c)
    return out


# ---------------------------------------------------------------- T2 標籤 → 下方空白

def rule_t2(ctx: TableContext) -> list[FieldCandidate]:
    out = []
    for c in sorted(ctx.table.cells, key=lambda c: (c.row, c.col)):
        if ctx.is_used(c) or ctx.cls(c) != "label" or c.row in ctx.header_rows:
            continue
        rt = ctx.table.right_of(c)
        if rt is not None and ctx.cls(rt) in ("blank", "inline"):
            continue
        bl = ctx.table.below(c)
        if bl is None or ctx.is_used(bl) or ctx.cls(bl) != "blank" or bl.col != c.col:
            continue
        out.append(_candidate(ctx, clean_label(c.text), bl, "T2", "below"))
        ctx.use(c, bl)
    return out


def apply_table_rules(ctx: TableContext, enable_detail_table: bool = True,
                      min_blank_rows: int = 2) -> list[FieldCandidate]:
    out: list[FieldCandidate] = []
    if enable_detail_table:
        out += rule_t3(ctx, min_blank_rows)
    out += rule_t1(ctx)
    out += rule_t4(ctx)
    out += rule_t2(ctx)
    return out
