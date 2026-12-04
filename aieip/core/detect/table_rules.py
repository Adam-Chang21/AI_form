"""② 表格型規則（規格 5.3）：T3 → T5 → T1 → T4 → T2。已被前一條規則使用的儲存格不再重複使用。

T5（二維表格）、重複標籤加上層標題為本版新增的通用規則，見 README「與規格的差異」。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..ir import Cell, Table
from ..models import Anchor, FieldCandidate, Location, Parent
from ..text_utils import clean_label, compact, is_blank, label_length, normalize, split_at_colon, strip_enumerator
from .classify import CellClass, classify_table
from .type_infer import infer_type


@dataclass
class TableContext:
    table: Table
    block: int
    classes: dict[tuple[int, int], CellClass]
    used: set[tuple[int, int]] = field(default_factory=set)
    header_rows: set[int] = field(default_factory=set)
    label_cells: dict[int, Cell] = field(default_factory=dict)   # id(candidate) → 提供標籤的儲存格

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

    def location(self, cell: Cell, paragraph: int | None = None, span: tuple[int, int] | None = None) -> Location:
        node = cell.path if paragraph is None else cell.paragraph_path(paragraph)
        return Location(node=node, span=span, page=self.table.page, bbox=cell.bbox)

    def cell_of(self, c: FieldCandidate) -> Cell | None:
        """欄位所在的儲存格（位置是格內段落時取它所在的格）。"""
        node = c.location.node or ""
        for cell in self.table.cells:
            if node == cell.path or node.startswith(cell.path + "/P"):
                return cell
        return None


def _candidate(ctx: TableContext, label: str, target: Cell, rule: str, direction: str,
               label_cell: Cell | None = None) -> FieldCandidate:
    c = FieldCandidate(label=label, location=ctx.location(target), detected_by=rule,
                       anchor=Anchor(label_text=label, direction=direction))
    if label_cell is not None:
        ctx.label_cells[id(c)] = label_cell
        c.label_node = label_cell.path
    return c


def _covers(outer: Cell, inner: Cell) -> bool:
    return outer.col <= inner.col and outer.last_col >= inner.last_col


def _owned_by_header(ctx: TableContext, cell: Cell) -> bool:
    """空白格正上方是涵蓋它的標籤格（欄標題）→ 這格屬於該欄標題。"""
    up = ctx.table.above(cell)
    return up is not None and ctx.cls(up) == "label" and _covers(up, cell)


def _is_column_header(ctx: TableContext, cell: Cell) -> bool:
    """標籤格正下方是同欄的空白格 → 它是自己那一欄的欄標題。"""
    bl = ctx.table.below(cell)
    return bl is not None and ctx.cls(bl) == "blank" and bl.col == cell.col


def _label_runs(ctx: TableContext, r: int) -> list[list[Cell]]:
    """該列中相鄰、未使用的 label 儲存格（≥ 2 個）。"""
    runs: list[list[Cell]] = []
    cur: list[Cell] = []
    for c in ctx.table.row_cells(r):
        ok = ctx.cls(c) == "label" and not ctx.is_used(c)
        if ok and cur and c.col == cur[-1].col + cur[-1].colspan:
            cur.append(c)
        else:
            if len(cur) >= 2:
                runs.append(cur)
            cur = [c] if ok else []
    if len(cur) >= 2:
        runs.append(cur)
    return runs


# ---------------------------------------------------------------- T3 明細表

def _expand_header(ctx: TableContext, run: list[Cell], r: int, start: int
                   ) -> tuple[list[tuple[str, Cell, Parent | None]], list[Cell]]:
    """多列表頭：表頭格下方（仍在表頭範圍內）有涵蓋於其欄位內的子標題時，展開為子欄位，
    子欄位的標籤是子標題、上層是上層標題，例如「Type of Purchase」下的「Research & Materials」「Equipment」。
    回傳（[(標籤, 決定欄位的儲存格, 上層)], 子標題儲存格）。"""
    t = ctx.table
    cols: list[tuple[str, Cell, Parent | None]] = []
    subs_all: list[Cell] = []
    for h in run:
        subs: list[Cell] = []
        for rr in range(r + h.rowspan, start):
            for c in t.row_cells(rr):
                if c.row == rr and h.col <= c.col and c.last_col <= h.last_col:
                    subs.append(c)
        if subs and all(ctx.cls(c) == "label" and not ctx.is_used(c) for c in subs):
            parent = Parent(label=clean_label(h.text), node=h.path)
            cols += [(clean_label(c.text), c, parent) for c in sorted(subs, key=lambda c: c.col)]
            subs_all += subs
        else:
            cols.append((clean_label(h.text), h, None))
    return cols, subs_all


def rule_t3(ctx: TableContext, min_blank_rows: int = 2) -> list[FieldCandidate]:
    t = ctx.table
    out: list[FieldCandidate] = []
    for r in range(t.n_rows):
        if r in ctx.header_rows:
            continue
        for run in _label_runs(ctx, r):
            # 欄標題很少以冒號結尾；一半以上以冒號結尾 → 是一般標籤（填寫區在各自下方），不是明細表表頭
            if sum(bool(re.search(r"[：:]\s*$", h.text)) for h in run) * 2 >= len(run):
                continue
            start = r + max(h.rowspan for h in run)
            cols, subs = _expand_header(ctx, run, r, start)
            blank_cols = set(range(len(cols)))
            n = 0
            k = start
            data_cells: list[Cell] = []
            while k < t.n_rows:
                row_blank: set[int] = set()
                row_cells: list[Cell] = []
                ok = True
                for idx, (_, h, _p) in enumerate(cols):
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

            headers = [cols[i] for i in sorted(blank_cols)]
            children = []
            for label, h, parent in headers:
                g = infer_type(label)
                if g.uncertain and parent is not None:
                    g2 = infer_type(f"{parent.label}{label}")
                    if not g2.uncertain:
                        g = g2
                first = t.cell_at(start, h.col)
                children.append(FieldCandidate(
                    label=label, type=g.type, format_hint=g.format_hint, type_uncertain=g.uncertain,
                    location=ctx.location(first), detected_by="T3", label_node=h.path,
                    parents=[parent] if parent is not None else [],
                    anchor=Anchor(label_text=label, direction="below")))
            title = "明細表"
            above = t.cell_at(r - 1, run[0].col) if r > 0 else None
            if (above is not None and not ctx.is_used(above) and ctx.cls(above) in ("title", "label")
                    and above.col <= run[0].col and above.last_col >= run[-1].last_col):
                title = clean_label(above.text)[:20] or title
                ctx.use(above)
            first_cell = t.cell_at(start, headers[0][1].col)
            loc = ctx.location(first_cell)
            boxes = [c.bbox for c in data_cells if c.bbox is not None]
            if boxes:
                loc.bbox = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                            max(b[2] for b in boxes), max(b[3] for b in boxes))
            out.append(FieldCandidate(
                label=title, type="detail_table", location=loc, detected_by="T3",
                anchor=Anchor(label_text="、".join(c.label for c in children), direction="below"),
                children=children, blank_rows=n))
            ctx.use(*run, *subs, *data_cells)
            ctx.header_rows.add(r)
    return out


# ---------------------------------------------------------------- T5 二維表格（列標籤 × 欄標題）

def _cells_under(ctx: TableContext, k: int, h: Cell) -> list[Cell]:
    """第 k 列中、剛好落在欄標題 h 欄範圍內的格子（含上方跨列下來的群組格），依欄排序；超出範圍時回傳空清單。"""
    out: list[Cell] = []
    col = h.col
    while col <= h.last_col:
        c = ctx.table.cell_at(k, col)
        if c is None or c.col != col or c.last_col > h.last_col:
            return []
        out.append(c)
        col = c.last_col + 1
    return out


def rule_t5(ctx: TableContext, min_rows: int = 2) -> list[FieldCandidate]:
    """一列欄標題（≥ 2 個相鄰標籤格），下方 ≥ 2 列對齊的資料列；每一欄在所有資料列中
    一律是標籤（列標籤欄）或一律是空白（填寫欄）。每個填寫格 → 一個欄位，標籤為欄標題、上層為列標籤。
    例如「文件｜收受日」下方「BOM｜（空白）」→ 群組「BOM」底下的欄位「收受日」。全部空白的資料列由 T3 明細表處理。"""
    t = ctx.table
    out: list[FieldCandidate] = []
    for r in range(t.n_rows):
        if r in ctx.header_rows:
            continue
        for run in _label_runs(ctx, r):
            if any(ctx.is_used(h) for h in run):
                continue
            k = r + max(h.rowspan for h in run)
            rows: list[list[Cell]] = []
            groups: list[list[list[Cell]]] = []          # 每列、每個欄標題底下的格子（列標籤欄可能有上層群組格）
            while k < t.n_rows:
                row: list[Cell] = []
                sub: list[list[Cell]] = []
                for h in run:
                    cs = _cells_under(ctx, k, h)
                    c = cs[-1] if cs else None
                    if (c is None or c.row != k or ctx.is_used(c) or ctx.cls(c) not in ("label", "title", "blank")
                            or (len(cs) > 1 and any(ctx.cls(x) not in ("label", "title") for x in cs))
                            or (ctx.cls(c) == "blank" and (c.col != h.col or c.last_col != h.last_col))):
                        row = []
                        break
                    row.append(c)
                    sub.append(cs)
                if not row or all(ctx.cls(c) != "blank" for c in row):
                    break
                rows.append(row)
                groups.append(sub)
                k += min(c.rowspan for c in row)
            if len(rows) < min_rows:
                continue
            kinds: list[str | None] = []
            for i in range(len(run)):
                col_cls = {"label" if ctx.cls(row[i]) in ("label", "title") else ctx.cls(row[i]) for row in rows}
                kinds.append(col_cls.pop() if len(col_cls) == 1 else None)
            if None in kinds or "label" not in kinds or "blank" not in kinds:
                continue
            # 列標籤欄全是長句（title）時，須是標籤欄在前、填寫欄在後的版面（檢查表「項目｜確認結果｜備註」）
            if any(kd == "label" and all(ctx.cls(row[i]) == "title" for row in rows) for i, kd in enumerate(kinds)) \
                    and kinds.index("blank") < max(i for i, kd in enumerate(kinds) if kd == "label"):
                continue
            for row, sub in zip(rows, groups):
                # 列標籤：有好幾欄（或欄標題底下有跨列的群組格）時，前面的是上層，最後一格是這一列的標籤
                lab_cells = [x for i, kd in enumerate(kinds) if kd == "label" for x in sub[i]]
                row_parents = [Parent(label=clean_label(x.text), node=x.path) for x in lab_cells]
                row_label = row_parents[-1].label
                for i, kd in enumerate(kinds):
                    if kd != "blank":
                        continue
                    header = clean_label(run[i].text)
                    g = infer_type(header)
                    if g.uncertain:
                        g2 = infer_type(row_label)
                        if not g2.uncertain:
                            g = g2
                    # 二維表格：列標籤是群組，欄標題是欄位
                    cand = _candidate(ctx, header, row[i], "T5", "right", run[i])
                    cand.parents = list(row_parents)
                    cand.type, cand.format_hint, cand.type_uncertain = g.type, g.format_hint, g.uncertain
                    out.append(cand)
                ctx.use(*row, *lab_cells)
            ctx.use(*run)
            ctx.header_rows.add(r)
    return out


# ---------------------------------------------------------------- T8 勾選格在選項左側（｜題目｜□｜選項｜□｜選項｜）

OPTION_TEXT_MAX = 8


def _row_sequence(t: Table, row: int, after_col: int) -> list[Cell]:
    """該列 after_col 右側依序出現的儲存格（含上方合併下來的格子，同一格只列一次）。"""
    seq: list[Cell] = []
    for col in range(after_col + 1, t.n_cols):
        c = t.cell_at(row, col)
        if c is not None and (not seq or seq[-1] is not c):
            seq.append(c)
    return seq


def rule_t8(ctx: TableContext) -> list[FieldCandidate]:
    """題目格右側（題目跨幾列就看幾列）每列都是「空白格＋選項文字」成對出現，且每列以選項文字或下一個題目結束
    → 一題選擇題，填寫位置為第一個空白格，選項依列由左至右。例如「Change Type｜□｜Application｜□｜Database」。
    以「空白格」結束的列（「Name｜____｜Date｜____」）是一般欄位，不套用。"""
    t = ctx.table
    out = []
    for q in sorted(t.cells, key=lambda c: (c.row, c.col)):
        if ctx.is_used(q) or ctx.cls(q) != "label":
            continue
        options: list[str] = []
        cells: list[Cell] = []
        ok = True
        for rr in range(q.row, q.row + q.rowspan):
            seq = _row_sequence(t, rr, q.last_col)
            i, row_opts = 0, 0
            while i < len(seq):
                c = seq[i]
                nxt = seq[i + 1] if i + 1 < len(seq) else None
                if ctx.cls(c) == "blank" and not ctx.is_used(c) and nxt is not None and _is_option_cell(ctx, nxt):
                    if c not in cells:
                        options.append(clean_label(nxt.text))
                        cells += [c, nxt]
                    row_opts += 1
                    i += 2
                elif ctx.cls(c) == "label":
                    break                                   # 下一個題目（例如同列的「Change Impact」）
                elif ctx.cls(c) == "blank" and all(ctx.cls(x) == "blank" for x in seq[i:]):
                    if row_opts:                            # 「…｜選項｜____」以空白結束 → 不是勾選格
                        ok = False
                    break
                else:
                    ok = False
                    break
            if not ok:
                break
        if not ok or len(options) < 2:
            continue
        first = cells[0]
        cand = _candidate(ctx, clean_label(q.text), first, "T8", "right", q)
        cand.type, cand.options = "choice", options
        out.append(cand)
        ctx.use(q, *cells)
    return out


def _is_option_cell(ctx: TableContext, c: Cell) -> bool:
    text = clean_label(c.text)
    return (ctx.cls(c) == "label" and not ctx.is_used(c) and bool(text) and not re.search(r"[：:]", c.text)
            and label_length(text) <= OPTION_TEXT_MAX)


# ---------------------------------------------------------------- T1 標籤 → 右側空白

def rule_t1(ctx: TableContext) -> list[FieldCandidate]:
    out = []
    for c in sorted(ctx.table.cells, key=lambda c: (c.row, c.col)):
        if ctx.is_used(c) or ctx.cls(c) != "label":
            continue
        rt = ctx.table.right_of(c)
        if rt is None or ctx.is_used(rt) or ctx.cls(rt) != "blank":
            continue
        # 右側空白格另有自己的欄標題、而這個標籤本身也是欄標題（例如會簽欄「技管｜主管」）→ 交給 T2
        if _owned_by_header(ctx, rt) and _is_column_header(ctx, c):
            continue
        # 有項目編號、沒有冒號、寬度超過半張表 → 段落標題（「13.  Check Type of Funding」），右側空白只是留白
        if _is_section_heading(ctx, c):
            continue
        # 位於同寬「標籤：」下方的無冒號文字（「5. Ship-to Location:」下的預設地址各行）→ 是內容，不是標籤
        if _is_content_under_heading(ctx, c):
            continue
        out.append(_candidate(ctx, clean_label(c.text), rt, "T1", "right", c))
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
        # 右側是行內樣式格（斜線選項「Faculty / Library / Admin /」等）→ 這個標籤屬於該格，由行內規則使用
        rt = ctx.table.right_of(c)
        if rt is not None and ctx.cls(rt) == "inline" and not ctx.is_used(rt):
            continue
        # 正下方是同欄的空白格 → 填寫區在下方（交給 T2），例如「1. Branch/Dept:」下方的空白格；
        # 正下方是行內樣式格（「1 of ____」）→ 這個標籤屬於該格，由行內規則處理
        bl = ctx.table.below(c)
        if (bl is not None and bl.col == c.col and ctx.cls(bl) in ("blank", "inline") and not ctx.is_used(bl)
                and c.row not in ctx.header_rows):
            continue
        cand = _candidate(ctx, clean_label(before), c, "T4", "same_cell", c)
        # 正下方是沒有冒號的一般文字（「5. Ship-to Location:」下方的預設地址）→ 內容可能已預填，低信心
        #（下方是同寬、非段落標題的文字；下一段的標題「24. Additional information…」不算）
        if (bl is not None and bl.col == c.col and bl.colspan == c.colspan and ctx.cls(bl) in ("label", "title")
                and not re.search(r"[：:]", bl.text) and not _is_enumerated(bl.text)):
            cand.confidence = "low"
            cand.add_note("下方已有文字，內容可能已預填")
        out.append(cand)
        ctx.use(c)
    return out


def _is_content_under_heading(ctx: TableContext, c: Cell) -> bool:
    if re.search(r"[：:]", c.text):
        return False
    up = ctx.table.above(c)
    while up is not None and up.col == c.col and up.colspan == c.colspan:
        if re.search(r"[：:]\s*$", up.text):
            # 該「標籤：」右側若有自己的填寫區（空白格、行內樣式格），它是一般標籤，下方是另一個欄位
            rt = ctx.table.right_of(up)
            return ctx.cls(up) == "label" and (rt is None or ctx.cls(rt) not in ("blank", "inline"))
        if re.search(r"[：:]", up.text) or ctx.cls(up) not in ("label", "title"):
            return False
        up = ctx.table.above(up)
    return False


def _is_enumerated(text: str) -> bool:
    t = compact(normalize(text))
    return strip_enumerator(t) != t


def _is_section_heading(ctx: TableContext, c: Cell) -> bool:
    return _is_enumerated(c.text) and not re.search(r"[：:]", c.text) and c.colspan * 2 >= ctx.table.n_cols


# ---------------------------------------------------------------- T2 標籤 → 下方空白

def rule_t2(ctx: TableContext) -> list[FieldCandidate]:
    out = []
    for c in sorted(ctx.table.cells, key=lambda c: (c.row, c.col)):
        if ctx.is_used(c) or ctx.cls(c) != "label" or c.row in ctx.header_rows:
            continue
        rt = ctx.table.right_of(c)
        # 右側是行內樣式格 → 這個標籤屬於該格（由行內規則使用）。
        # 右側空白格若仍未被使用，表示 T1 已判斷它屬於別的欄標題，這裡照常往下找。
        if rt is not None and ctx.cls(rt) == "inline":
            continue
        bl = ctx.table.below(c)
        if bl is None or ctx.is_used(bl) or ctx.cls(bl) != "blank" or bl.col != c.col:
            continue
        out.append(_candidate(ctx, clean_label(c.text), bl, "T2", "below", c))
        ctx.use(c, bl)
    return out


# ---------------------------------------------------------------- 重複標籤加上層標題

PARENT_MAX_LEN = 12


def _label_cell(ctx: TableContext, c: FieldCandidate) -> Cell | None:
    """提供標籤的格子；標籤和填寫位置在同一格（Signature:____）時就是欄位所在的格子。"""
    cell = ctx.label_cells.get(id(c))
    if cell is None:
        cell = ctx.cell_of(c)
    return cell


def _field_cells(ctx: TableContext, cands: list[FieldCandidate]) -> set[tuple[int, int]]:
    """欄位用到的格子（填寫位置與提供標籤的格子）：這些格子是欄位，不是上層標題。"""
    out = set()
    for c in cands:
        cell = ctx.cell_of(c)
        if cell is not None:
            out.add((cell.row, cell.col))
        lc = ctx.label_cells.get(id(c))
        if lc is not None:
            out.add((lc.row, lc.col))
    return out


def _add_parent(c: FieldCandidate, label: str, cell: Cell | None) -> None:
    """加一層上層節點（放在最外層）。"""
    c.parents.insert(0, Parent(label=label, node=cell.path if cell is not None else None))


# ---------------------------------------------------------------- T9 分組列（左側群組名跨多列 × 右側子標籤）

def _row_band(ctx: TableContext, cell: Cell) -> Cell | None:
    """cell 左側跨多列、涵蓋 cell 所在列的格子中最靠近的一格；它的列範圍就是一個分組。"""
    spans = [x for x in ctx.table.cells
             if x.last_col < cell.col and x.rowspan >= 2 and x.rowspan > cell.rowspan
             and x.row <= cell.row and x.last_row >= cell.last_row]
    return max(spans, key=lambda x: x.col, default=None)


def qualify_row_groups(ctx: TableContext, cands: list[FieldCandidate], checkbox: bool = True) -> list[FieldCandidate]:
    """左側有跨多列的群組名、右側每列一個子標籤，且表格中 ≥ 2 組的子標籤依序完全相同（重複的分組結構）
    → 子欄位加上上層「群組名」（群組名保留整句）；群組最左側跨整組的空白格是勾選框，標籤為群組名，子欄位掛在它底下。
    例如核准區塊：｜□｜Requesting Branch/Department Manager…｜Signature: / Date: / Printed Name & Title:｜。
    回傳新增的勾選框欄位。"""
    t = ctx.table
    fields = _field_cells(ctx, cands)
    groups: dict[tuple[int, int], list[tuple[FieldCandidate, Cell]]] = {}
    for c in cands:
        cell = _label_cell(ctx, c)
        band = _row_band(ctx, cell) if cell is not None else None
        if band is not None:
            groups.setdefault((band.row, band.last_row), []).append((c, cell))
    by_seq: dict[tuple[str, ...], list[tuple[int, int]]] = {}
    for key, members in groups.items():
        members.sort(key=lambda m: (m[1].row, m[1].col))
        by_seq.setdefault(tuple(m[0].label for m in members), []).append(key)
    out = []
    for seq, keys in by_seq.items():
        if len(keys) < 2 or len(seq) < 2:
            continue
        for r0, r1 in keys:
            members = groups[(r0, r1)]
            limit = min(cell.col for _, cell in members)
            left = [x for x in t.row_cells(r0) if x.last_col < limit and x.last_row <= r1]
            names = [x for x in left if ctx.cls(x) in ("label", "title") and (x.row, x.col) not in fields
                     and clean_label(x.text)]
            if not names:
                continue
            name_cell = names[0]
            name = clean_label(name_cell.text)
            for c, _ in members:
                _add_parent(c, name, name_cell)
            box = next((x for x in left if x.col < name_cell.col and x.last_row == r1 and ctx.cls(x) == "blank"
                        and not ctx.is_used(x)), None)
            if box is not None and checkbox:          # checkbox=False：T9 停用
                # 群組本身是一個勾選框：標籤就是群組名，組樹時子欄位掛在它底下
                cb = _candidate(ctx, name, box, "T9", "right", name_cell)
                cb.type = "checkbox"
                out.append(cb)
                ctx.use(box)
    return out


# ---------------------------------------------------------------- 重複標籤加上層標題

def _parent_title(ctx: TableContext, c: FieldCandidate, fields: set[tuple[int, int]]) -> tuple[str, Cell] | None:
    """欄位的上層標題：① 標籤格正上方涵蓋它、比它寬的標題格（「電子製程」之下的「生管」）；
    ② 往上最近的整列區塊標題（「Change Implementation」）。本身是欄位的格子不算標題，跳過繼續往上找。"""
    t = ctx.table
    cell = _label_cell(ctx, c)
    if cell is None:
        return None
    up = t.above(cell)
    if (up is not None and up.colspan > cell.colspan and _covers(up, cell)
            and ctx.cls(up) in ("label", "title") and (up.row, up.col) not in fields):
        parent = clean_label(up.text)
        if parent and label_length(parent) <= PARENT_MAX_LEN:
            return parent, up
    for r in range(cell.row - 1, -1, -1):
        row = t.row_cells(r)
        if len(row) != 1 or row[0].col != 0 or row[0].colspan != t.n_cols:
            continue
        x = row[0]
        if (x.row, x.col) in fields or ctx.cls(x) not in ("label", "title"):
            continue
        parent = clean_label(x.text)
        return (parent, x) if parent and label_length(parent) <= PARENT_MAX_LEN else None
    return None


def qualify_duplicate_labels(ctx: TableContext, cands: list[FieldCandidate]) -> None:
    """同一表格中（上層也相同的）標籤重複時，以上層標題區分：加一層上層節點（見 _parent_title）。
    例如兩個「生管」分別在「電子製程」「機械製程」之下。
    同名欄位的上層標題全部相同（例如三組並排的「Vendor」都在同一個區塊標題下）時，接了也分不開，
    不加標題；同名欄位由欄位樹上的位置區分。"""
    fields = _field_cells(ctx, cands)
    same: dict[tuple, list[FieldCandidate]] = {}
    for c in cands:
        same.setdefault((tuple(p.label for p in c.parents), c.label), []).append(c)
    for members in same.values():
        if len(members) < 2:
            continue
        parents = [_parent_title(ctx, c, fields) for c in members]
        if len({p[0] if p else None for p in parents}) < 2:
            continue
        for c, p in zip(members, parents):
            if p:
                _add_parent(c, p[0], p[1])


# ---------------------------------------------------------------- T6 標籤上方空白格（填寫區在上、標籤在下）

def rule_t6(ctx: TableContext) -> list[FieldCandidate]:
    """標籤格正上方是同寬的空白格，且標籤下方沒有空白格（否則屬於 T2）→ 上方空白格是填寫區。
    常見於簽名欄：簽名空間在上、「Requestor's Signature / Date」在下。
    標籤像簽核欄（簽名、核准、日期…）時高信心，否則低信心（可能只是空白的間隔列）。"""
    out = []
    for c in sorted(ctx.table.cells, key=lambda c: (c.row, c.col)):
        if ctx.is_used(c) or ctx.cls(c) != "label" or c.row in ctx.header_rows:
            continue
        up = ctx.table.above(c)
        if (up is None or ctx.is_used(up) or ctx.cls(up) != "blank"
                or up.col != c.col or up.colspan != c.colspan):
            continue
        bl = ctx.table.below(c)
        if bl is not None and ctx.cls(bl) == "blank" and not ctx.is_used(bl):
            continue
        label = clean_label(c.text)
        cand = _candidate(ctx, label, up, "T6", "below", c)
        if not SIGN_OFF_RE.search(label):
            cand.confidence = "low"
        out.append(cand)
        ctx.use(c, up)
    return out


SIGN_OFF_RE = re.compile(r"簽|核|章|日期|sign|approv|date|stamp", re.I)


# ---------------------------------------------------------------- T10 列標題＋格內小標題（｜Purchase Cost｜QTY｜Amount｜）

SUB_LABEL_MAX = 8


def _has_fill(ctx: TableContext, nxt: Cell | None) -> bool:
    """右側是填寫位置（可能已被其他規則用掉，例如「Frequency｜____」已由 T1 偵測）。"""
    return nxt is not None and ctx.cls(nxt) in ("blank", "inline")


def _is_sub_label(ctx: TableContext, c: Cell, head: Cell) -> bool:
    text = clean_label(c.text)
    if (ctx.is_used(c) or ctx.cls(c) != "label" or not text or re.search(r"[：:]", c.text)
            or label_length(text) > SUB_LABEL_MAX or c.rowspan != head.rowspan):
        return False
    bl = ctx.table.below(c)            # 下方是同寬空白格 → 它是欄標題（T2），不是格內小標題
    return not (bl is not None and ctx.cls(bl) == "blank" and bl.col == c.col and bl.colspan == c.colspan)


def rule_t10(ctx: TableContext) -> list[FieldCandidate]:
    """標籤格右側接著 ≥ 2 個短標籤格（無冒號），這些短標籤格各自沒有填寫位置，且同一列之後還有另一組「標籤＋填寫位置」
    （表示這一列是填寫列，不是說明或代碼圖例）
    → 短標籤格本身就是填寫位置（在小標題旁填寫），標籤為小標題、上層為列標題。
    結構上也可能只是說明文字，所以一律低信心，交給 AI 判斷是否啟用。"""
    t = ctx.table
    out = []
    for r in range(t.n_rows):
        if r in ctx.header_rows:
            continue
        cells = t.row_cells(r)
        i = 0
        while i < len(cells):
            head = cells[i]
            if ctx.is_used(head) or ctx.cls(head) != "label" or re.search(r"[：:]\s*$", head.text):
                i += 1
                continue
            j, subs = i + 1, []
            while j < len(cells) and _is_sub_label(ctx, cells[j], head) and not _has_fill(
                    ctx, cells[j + 1] if j + 1 < len(cells) else None):
                subs.append(cells[j])
                j += 1
            end_ok = j < len(cells) and ctx.cls(cells[j]) == "label" and _has_fill(
                ctx, cells[j + 1] if j + 1 < len(cells) else None)
            if len(subs) < 2 or not end_ok:
                i += 1
                continue
            parent = Parent(label=clean_label(head.text), node=head.path)
            for s in subs:
                cand = _candidate(ctx, clean_label(s.text), s, "T10", "same_cell", s)
                cand.parents = [parent]
                cand.confidence = "low"
                out.append(cand)
            ctx.use(head, *subs)
            i = j
    return out


# ---------------------------------------------------------------- T7 預留文字（範本的示範文字）

ECHO_RE = re.compile(r"^(?P<label>[^：:]+?)\s*[：:]\s*(?P<echo>\S.*?)\s*$")
PLACEHOLDER_MAX = 12


def _placeholder_item(text: str) -> str | None:
    """可當作預留文字的段落：非空白、短、無勾選符號／底線；含冒號時只接受「標籤： 標籤」的重複寫法。"""
    t = text.strip()
    if is_blank(t) or MARKS_OR_LINES_RE.search(t):
        return None
    m = ECHO_RE.match(t)
    if m:
        t = m.group("label") if clean_label(m.group("echo")) == clean_label(m.group("label")) else ""
    t = clean_label(t)
    return t if t and label_length(t) <= PLACEHOLDER_MAX else None


MARKS_OR_LINES_RE = re.compile(r"[□☐○☑☒]|[_＿]{2,}")


def rule_t7(ctx: TableContext) -> list[FieldCandidate]:
    """範本中示範用的預留文字（例如 Office 範本的「收件者姓名」「街道地址」），低信心：
    (a) 儲存格第一段是冒號結尾的標題（「收件者：」），後面 ≥ 2 段短文字 → 每段一個欄位（標籤為該段文字、上層為標題）；
    (b) 標籤格右側的儲存格有 ≥ 2 段短文字 → 每段一個欄位（上層為左側標籤）；
    (c) 「標籤： 標籤」的重複寫法（「日期： 日期」）→ 冒號後的文字是預留位置。"""
    out = []
    t = ctx.table
    for c in sorted(t.cells, key=lambda c: (c.row, c.col)):
        if ctx.is_used(c) or ctx.cls(c) == "blank":
            continue
        paras = c.paragraphs
        heading, start, heading_node = None, 0, None
        first = paras[0].strip() if paras else ""
        if re.search(r"[：:]$", first) and label_length(clean_label(first)) <= PLACEHOLDER_MAX:
            heading, start, heading_node = clean_label(first), 1, c.paragraph_path(0)
        else:
            left = t.left_of(c)
            if left is not None and ctx.cls(left) == "label" and not ctx.is_used(left):
                heading, heading_node = clean_label(left.text), left.path
        items = [(pi, _placeholder_item(p)) for pi, p in enumerate(paras) if pi >= start]
        good = [(pi, it) for pi, it in items if it]
        found = []
        if heading and len(good) >= 2 and len(good) == len([p for p in paras[start:] if p.strip()]):
            for pi, it in good:
                found.append((pi, it, None, Parent(label=heading, node=heading_node)))
        else:
            for pi, p in enumerate(paras):
                m = ECHO_RE.match(p.strip())
                if m and clean_label(m.group("echo")) == clean_label(m.group("label")):
                    lab = clean_label(m.group("label"))
                    off = len(p) - len(p.lstrip())
                    found.append((pi, lab, (off + m.start("echo"), off + m.end("echo")), None))
        for pi, lab, span, parent in found:
            cand = FieldCandidate(label=lab, location=ctx.location(c, paragraph=pi, span=span), detected_by="T7",
                                  anchor=Anchor(label_text=lab, direction="same_cell"), confidence="low",
                                  parents=[parent] if parent else [])
            cand.add_note("預留文字（範本的示範文字），請確認是否為填寫位置")
            out.append(cand)
        if found:
            ctx.use(c)
    return out


def apply_table_rules(ctx: TableContext, enable_detail_table: bool = True,
                      min_blank_rows: int = 2, disabled: frozenset[str] | set[str] = frozenset()) -> list[FieldCandidate]:
    """依序執行表格型規則；disabled 中的規則（設定檔 detect.disabled_rules）不執行。"""
    out: list[FieldCandidate] = []
    steps = [("T3", lambda: rule_t3(ctx, min_blank_rows) if enable_detail_table else []),
             ("T5", lambda: rule_t5(ctx)), ("T8", lambda: rule_t8(ctx)), ("T1", lambda: rule_t1(ctx)),
             ("T4", lambda: rule_t4(ctx)), ("T2", lambda: rule_t2(ctx)), ("T6", lambda: rule_t6(ctx)),
             ("T10", lambda: rule_t10(ctx))]
    for rule, run in steps:
        if rule not in disabled:
            out += run()
    return out
