"""PDF 線條、框線、表格格線重建。

PDF 裡沒有「表格」或「儲存格」，只有座標上的字與線。本模組只處理幾何資料
（pdfplumber 的 lines / rects / curves 字典），不依賴 PDF 檔，方便以程式組合資料做單元測試。

座標系統：x 向右、top 向下（與 pdfplumber 的 top / bottom 相同），單位為 point。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

BBox = tuple[float, float, float, float]


@dataclass
class Segment:
    orient: str          # "h"（水平）或 "v"（垂直）
    pos: float           # 水平線的 y；垂直線的 x
    start: float         # 沿線方向的起點（水平線為 x0，垂直線為 top）
    end: float

    @property
    def length(self) -> float:
        return self.end - self.start

    def bbox(self) -> BBox:
        if self.orient == "h":
            return (self.start, self.pos, self.end, self.pos)
        return (self.pos, self.start, self.pos, self.end)


@dataclass
class GridCell:
    row: int
    col: int
    rowspan: int
    colspan: int
    bbox: BBox


@dataclass
class GridTable:
    n_rows: int
    n_cols: int
    cells: list[GridCell]
    bbox: BBox
    xs: list[float] = field(default_factory=list)
    ys: list[float] = field(default_factory=list)


@dataclass
class Geometry:
    h: list[Segment]
    v: list[Segment]
    checkboxes: list[BBox]


DEFAULTS = {
    "angle_tolerance_deg": 1.0,
    "thin_rect_max": 2.0,
    "merge_pos_tol": 1.0,
    "merge_gap_tol": 2.0,
    "intersect_tol": 2.0,
    "grid_snap_tol": 2.0,
    "edge_coverage": 0.6,
    "checkbox_min": 6.0,
    "checkbox_max": 16.0,
    "checkbox_ratio_tol": 0.2,
}


def _c(cfg: dict | None, key: str) -> float:
    if cfg and key in cfg:
        return cfg[key]
    return DEFAULTS[key]


# ---------------------------------------------------------------- 1～3、5：收集線段

def _segment_from_points(x0, y0, x1, y1, cfg) -> Segment | None:
    dx, dy = abs(x1 - x0), abs(y1 - y0)
    if dx == 0 and dy == 0:
        return None
    tol = math.tan(math.radians(_c(cfg, "angle_tolerance_deg")))
    if dy <= dx * tol:
        return Segment("h", (y0 + y1) / 2, min(x0, x1), max(x0, x1))
    if dx <= dy * tol:
        return Segment("v", (x0 + x1) / 2, min(y0, y1), max(y0, y1))
    return None  # 斜線忽略


def is_checkbox_rect(w: float, h: float, cfg: dict | None = None) -> bool:
    lo, hi = _c(cfg, "checkbox_min"), _c(cfg, "checkbox_max")
    if not (lo <= w <= hi and lo <= h <= hi):
        return False
    return abs(w / h - 1) <= _c(cfg, "checkbox_ratio_tol")


def collect_segments(lines: list[dict], rects: list[dict], curves: list[dict] | None = None,
                     cfg: dict | None = None) -> Geometry:
    """收集線段與矩形四邊，分成水平／垂直，並辨識細長填滿矩形與小正方形（核取方塊）。"""
    segs: list[Segment] = []
    boxes: list[BBox] = []
    thin = _c(cfg, "thin_rect_max")

    for ln in lines:
        pts = ln.get("pts")
        if pts and len(pts) >= 2:
            (x0, y0), (x1, y1) = pts[0], pts[-1]
        else:
            x0, y0, x1, y1 = ln["x0"], ln["top"], ln["x1"], ln["bottom"]
        s = _segment_from_points(x0, y0, x1, y1, cfg)
        if s:
            segs.append(s)

    for rc in rects:
        x0, top, x1, bottom = rc["x0"], rc["top"], rc["x1"], rc["bottom"]
        w, h = x1 - x0, bottom - top
        stroke = rc.get("stroke", True)
        fill = rc.get("fill", False)
        if w < thin and h < thin:
            continue                                    # 點
        if h < thin:                                    # 細長矩形 → 水平線
            if fill or stroke:
                segs.append(Segment("h", (top + bottom) / 2, x0, x1))
            continue
        if w < thin:                                    # 細長矩形 → 垂直線
            if fill or stroke:
                segs.append(Segment("v", (x0 + x1) / 2, top, bottom))
            continue
        if not stroke:
            continue                                    # 只有填色的矩形（儲存格網底）不是框線
        if is_checkbox_rect(w, h, cfg):
            boxes.append((x0, top, x1, bottom))         # 核取方塊，不參與表格重建
            continue
        segs.append(Segment("h", top, x0, x1))
        segs.append(Segment("h", bottom, x0, x1))
        segs.append(Segment("v", x0, top, bottom))
        segs.append(Segment("v", x1, top, bottom))

    for cv in curves or []:
        pts = cv.get("pts") or []
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            s = _segment_from_points(ax, ay, bx, by, cfg)
            if s:
                segs.append(s)

    h = merge_segments([s for s in segs if s.orient == "h"], cfg)
    v = merge_segments([s for s in segs if s.orient == "v"], cfg)
    return Geometry(h=h, v=v, checkboxes=boxes)


# ---------------------------------------------------------------- 4：合併線段

def merge_segments(segs: list[Segment], cfg: dict | None = None) -> list[Segment]:
    """同一方向、位置差 < merge_pos_tol、端點間距 < merge_gap_tol 者合併為一條。"""
    if not segs:
        return []
    pos_tol, gap_tol = _c(cfg, "merge_pos_tol"), _c(cfg, "merge_gap_tol")
    orient = segs[0].orient
    ordered = sorted(segs, key=lambda s: s.pos)
    # 依位置分群（鏈結：相鄰差 < pos_tol）
    groups: list[list[Segment]] = [[ordered[0]]]
    for s in ordered[1:]:
        if s.pos - groups[-1][-1].pos < pos_tol:
            groups[-1].append(s)
        else:
            groups.append([s])
    out: list[Segment] = []
    for g in groups:
        g.sort(key=lambda s: s.start)
        cur = [g[0]]
        cur_end = g[0].end
        for s in g[1:]:
            if s.start - cur_end < gap_tol:
                cur.append(s)
                cur_end = max(cur_end, s.end)
            else:
                out.append(_merged(orient, cur, cur_end))
                cur, cur_end = [s], s.end
        out.append(_merged(orient, cur, cur_end))
    return sorted(out, key=lambda s: (s.pos, s.start))


def _merged(orient: str, segs: list[Segment], end: float) -> Segment:
    total = sum(max(s.length, 1e-6) for s in segs)
    pos = sum(s.pos * max(s.length, 1e-6) for s in segs) / total
    return Segment(orient, pos, min(s.start for s in segs), end)


# ---------------------------------------------------------------- 表格重建

def _intersects(h: Segment, v: Segment, tol: float) -> bool:
    return (h.start - tol <= v.pos <= h.end + tol) and (v.start - tol <= h.pos <= v.end + tol)


def snap(values: list[float], tol: float) -> list[float]:
    """相近座標（< tol）合併為同一條。"""
    out: list[list[float]] = []
    for v in sorted(values):
        if out and v - out[-1][-1] < tol:
            out[-1].append(v)
        else:
            out.append([v])
    return [sum(g) / len(g) for g in out]


class _UF:
    def __init__(self, n: int):
        self.p = list(range(n))

    def find(self, a: int) -> int:
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def connected_components(h: list[Segment], v: list[Segment], tol: float) -> list[tuple[list[int], list[int]]]:
    """依水平線與垂直線的相交關係分群；回傳 [(水平線索引, 垂直線索引), ...]。"""
    n = len(h) + len(v)
    uf = _UF(n)
    for i, hs in enumerate(h):
        for j, vs in enumerate(v):
            if _intersects(hs, vs, tol):
                uf.union(i, len(h) + j)
    groups: dict[int, tuple[list[int], list[int]]] = {}
    for i in range(len(h)):
        groups.setdefault(uf.find(i), ([], []))[0].append(i)
    for j in range(len(v)):
        groups.setdefault(uf.find(len(h) + j), ([], []))[1].append(j)
    return list(groups.values())


def _coverage(segs: list[Segment], pos: float, a: float, b: float, tol: float) -> float:
    """位置 pos（±tol）上的線段覆蓋區間 [a, b] 的比例。"""
    if b <= a:
        return 0.0
    intervals = sorted((max(s.start, a), min(s.end, b)) for s in segs
                       if abs(s.pos - pos) < tol and s.end > a and s.start < b)
    covered = 0.0
    cur_a = cur_b = None
    for x, y in intervals:
        if cur_b is None or x > cur_b:
            if cur_b is not None:
                covered += cur_b - cur_a
            cur_a, cur_b = x, y
        else:
            cur_b = max(cur_b, y)
    if cur_b is not None:
        covered += cur_b - cur_a
    return covered / (b - a)


def build_grid_table(h: list[Segment], v: list[Segment], cfg: dict | None = None) -> GridTable | None:
    """以一組相連的線段建立表格：
    1. 水平線 y、垂直線 x 建立格線（相近座標合併）
    2. 每個最小格子檢查四邊是否有線；相鄰格子間沒有線即視為合併
    3. 碰到外側沒有線的格子屬於表格外，捨棄
    """
    snap_tol = _c(cfg, "grid_snap_tol")
    cov = _c(cfg, "edge_coverage")
    xs = snap([s.pos for s in v], snap_tol)
    ys = snap([s.pos for s in h], snap_tol)
    if len(xs) < 2 or len(ys) < 2:
        return None
    nr, nc = len(ys) - 1, len(xs) - 1

    def h_edge(k: int, j: int) -> bool:          # 第 k 條水平格線在第 j 欄是否有線
        return _coverage(h, ys[k], xs[j], xs[j + 1], snap_tol) >= cov

    def v_edge(k: int, i: int) -> bool:          # 第 k 條垂直格線在第 i 列是否有線
        return _coverage(v, xs[k], ys[i], ys[i + 1], snap_tol) >= cov

    outside = nr * nc
    uf = _UF(nr * nc + 1)
    idx = lambda i, j: i * nc + j  # noqa: E731
    for i in range(nr):
        for j in range(nc):
            if not h_edge(i, j):
                uf.union(idx(i, j), outside if i == 0 else idx(i - 1, j))
            if i == nr - 1 and not h_edge(i + 1, j):
                uf.union(idx(i, j), outside)
            if not v_edge(j, i):
                uf.union(idx(i, j), outside if j == 0 else idx(i, j - 1))
            if j == nc - 1 and not v_edge(j + 1, i):
                uf.union(idx(i, j), outside)

    out_root = uf.find(outside)
    regions: dict[int, list[tuple[int, int]]] = {}
    for i in range(nr):
        for j in range(nc):
            r = uf.find(idx(i, j))
            if r != out_root:
                regions.setdefault(r, []).append((i, j))
    if not regions:
        return None

    used_rows = sorted({i for cells in regions.values() for i, _ in cells})
    used_cols = sorted({j for cells in regions.values() for _, j in cells})
    row_map = {r: k for k, r in enumerate(used_rows)}
    col_map = {c: k for k, c in enumerate(used_cols)}

    cells: list[GridCell] = []
    taken: set[tuple[int, int]] = set()
    for members in sorted(regions.values(), key=lambda m: min(m)):
        r0 = min(i for i, _ in members)
        r1 = max(i for i, _ in members)
        c0 = min(j for _, j in members)
        c1 = max(j for _, j in members)
        rr0, cc0 = row_map[r0], col_map[c0]
        if (rr0, cc0) in taken:
            continue
        rowspan = row_map[r1] - rr0 + 1
        colspan = col_map[c1] - cc0 + 1
        for a in range(rr0, rr0 + rowspan):
            for b in range(cc0, cc0 + colspan):
                taken.add((a, b))
        cells.append(GridCell(rr0, cc0, rowspan, colspan, (xs[c0], ys[r0], xs[c1 + 1], ys[r1 + 1])))
    cells.sort(key=lambda c: (c.row, c.col))
    bbox = (min(c.bbox[0] for c in cells), min(c.bbox[1] for c in cells),
            max(c.bbox[2] for c in cells), max(c.bbox[3] for c in cells))
    return GridTable(n_rows=len(used_rows), n_cols=len(used_cols), cells=cells, bbox=bbox,
                     xs=[xs[c] for c in used_cols] + [xs[used_cols[-1] + 1]],
                     ys=[ys[r] for r in used_rows] + [ys[used_rows[-1] + 1]])


def find_tables(geom: Geometry, cfg: dict | None = None) -> tuple[list[GridTable], list[Segment], list[Segment]]:
    """重建頁面上的所有表格。
    回傳 (表格清單, 不屬於任何表格的水平線, 不屬於任何表格的垂直線)。
    """
    tol = _c(cfg, "intersect_tol")
    tables: list[GridTable] = []
    free_h: list[Segment] = []
    free_v: list[Segment] = []
    for hi, vi in connected_components(geom.h, geom.v, tol):
        hs = [geom.h[i] for i in hi]
        vs = [geom.v[j] for j in vi]
        t = build_grid_table(hs, vs, cfg) if len(hs) >= 2 and len(vs) >= 2 else None
        if t is None:
            free_h.extend(hs)
            free_v.extend(vs)
        else:
            tables.append(t)
    tables.sort(key=lambda t: (t.bbox[1], t.bbox[0]))
    return tables, sorted(free_h, key=lambda s: (s.pos, s.start)), free_v
