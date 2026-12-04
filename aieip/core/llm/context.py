"""提示詞裡描述位置的文字（2026-11-28 輸入方式實驗選出的給法，docs/llm_design.md 第 4 節）。

和實驗程式逐字相同（由 aieip/tests/test_llm_flow.py 對照實驗的題目檢查）：
- position(doc, c, diags)：要判斷的位置、標籤在哪一格、上層標題、四周的格子（實驗的「第四版位置說明」，
  docs/experiments/2026-11-27-ecn-prompts/run.py 的 ctx4）。
- chain_lines(doc, c, label)：同一欄往上、同一列往左的標題（只給標籤所在方向的那一串）。
- label_row(doc, c)：標籤在上方時，標籤所在那一列由左到右各格的文字（例如簽核欄的一排職稱）。
- diag_cells(source)：Word 表格中預先畫了對角斜線的格子（表示不用填）；解析器不讀斜線，這裡另外從原檔讀。
"""
from __future__ import annotations

import io
import re

from ..ir import Document, Paragraph, Table
from ..models import FieldCandidate

NEAR_CUT = 40
SLASH = "這一格預先畫了一條對角斜線（表單上預先畫斜線，表示這一格不適用、不用填）"


def norm(s: str) -> str:
    s = re.sub(r"[\s/／:：]", "", s or "")
    return re.sub(r"^[\(（][A-Za-z0-9][\)）]", "", s)


def cell_text(cell, cut: int | None = NEAR_CUT) -> str:
    """格子的文字：一字一段（直排字）合併成一個詞，其他段落以「 / 」連接。"""
    if cell is None:
        return "（沒有格子）"
    ps = [x.strip() for x in cell.paragraphs if x.strip()]
    if not ps:
        return "（沒有文字）"
    t = "".join(ps) if len(ps) > 1 and all(len(x) <= 3 for x in ps) else " / ".join(ps)
    return t if cut is None or len(t) <= cut else t[:cut] + "…"


def clean(txt: str) -> str:
    """去掉中文字之間為了排版加的空白（「相      關      單      位」→「相關單位」）。"""
    txt = re.sub(r"\s+", " ", txt.replace(" / ", "")).strip()
    return re.sub(r"(?<=[一-鿿]) (?=[一-鿿(（])", "", txt)


def diag_cells(source: bytes | None, source_format: str) -> dict[int, set[tuple[int, int]]]:
    """Word 表格中畫了對角斜線（tl2br／tr2bl 框線）的格子：{表格序號: {(列, 欄)}}，列、欄 0 起算（展開後的格線）。
    不是 Word 檔或沒有原檔時回傳空的對照表。"""
    if not source or source_format != "docx":
        return {}
    import docx
    from docx.oxml.ns import qn
    out: dict[int, set[tuple[int, int]]] = {}
    for ti, t in enumerate(docx.Document(io.BytesIO(source)).tables):
        s = set()
        for ri, row in enumerate(t._tbl.tr_lst):
            ci = 0
            for tc in row.tc_lst:
                pr = tc.tcPr
                span = 1
                if pr is not None:
                    gs = pr.find(qn("w:gridSpan"))
                    if gs is not None:
                        span = int(gs.get(qn("w:val")))
                    b = pr.find(qn("w:tcBorders"))
                    if b is not None and any(
                            (e := b.find(qn(tag))) is not None and e.get(qn("w:val")) not in (None, "nil", "none")
                            for tag in ("w:tl2br", "w:tr2bl")):
                        s.add((ri, ci))
                ci += span
        out[ti] = s
    return out


# ================================================================ 位置說明

def _where_rel(t, o) -> str:
    """o 相對於 t 的方向：上方、左邊、右邊、下方。"""
    rows_overlap = o.row < t.row + t.rowspan and t.row < o.row + o.rowspan
    cols_overlap = o.col <= t.last_col and t.col <= o.last_col
    if cols_overlap and o.row < t.row:
        return "上方"
    if rows_overlap and o.col < t.col:
        return "左邊"
    if rows_overlap and o.col > t.col:
        return "右邊"
    return "附近"


def _find_label_cell(tab, t, label: str):
    """在同一列左側、同一欄上方找出寫著標籤的格子（最近的優先）；找不到回傳 None。"""
    key = norm(label)
    if not key:
        return None
    cands = []
    for k in range(1, 6):
        c = tab.cell_at(t.row, t.col - k) if t.col - k >= 0 else None
        if c is not None and c is not t and key in norm(cell_text(c, None)):
            cands.append((k, c))
            break
    for k in range(1, 8):
        c = tab.cell_at(t.row - k, t.col) if t.row - k >= 0 else None
        if c is not None and c is not t and key in norm(cell_text(c, None)):
            cands.append((k, c))
            break
    return min(cands, key=lambda x: x[0])[1] if cands else None


def _question_lines(cell, k: int) -> list[str]:
    """格內第 k 段起屬於同一題的幾行：第 k 段，加上後面以 □ 開頭的接續行（遇到下一題的「(X)」就停）。"""
    ps = cell.paragraphs
    lines = [ps[k].strip()]
    for x in ps[k + 1:]:
        x = x.strip()
        if not x or re.match(r"^[\(（][A-Za-z][\)）]", x) or not x.startswith("□"):
            break
        lines.append(x)
    return lines


def _table_index(doc: Document, block) -> int:
    return sum(isinstance(b, Table) for b in doc.blocks[:doc.block_index(block)])


def position(doc: Document, c: FieldCandidate, diags: dict) -> dict:
    """回傳 {subject: 問句裡指稱位置的說法, lines: 說明位置的幾行}。"""
    label = c.label
    w = doc.where(c.location.node)
    lines: list[str] = []
    if w is not None and w.cell is not None and w.table is not None:
        t, tab = w.cell, w.table
        dset = diags.get(_table_index(doc, w.block), set())
        diag = lambda cell: cell is not None and (cell.row, cell.col) in dset  # noqa: E731
        if w.paragraph is not None:          # 格內的某一段（行內欄位、選擇題）
            ql = _question_lines(t, w.paragraph)
            own = ql[0]
            if norm(label) and norm(label) in norm(own):
                if re.search(re.escape(label) + r"[：:]\s", own + " "):
                    subject = f"這一行裡「{label}：」後面的空白處"
                else:
                    subject = f"「{label}」所在的這一行"
                lines.append(f"要判斷的位置是一格裡的一行，這一行寫著：{own}")
                left = tab.left_of(t)
                ltxt = "".join(x.strip() for x in left.paragraphs) if left is not None else ""
                if 0 < len(norm(ltxt)) <= 10:
                    lines.append(f"這一列左側的列標題：{cell_text(left)}")
            else:
                lab = doc.resolve(c.label_node) if c.label_node else _find_label_cell(tab, t, label)
                d = _where_rel(t, lab) if lab is not None else None
                subject = (f"標籤「{label}」{ {'上方': '下方', '左邊': '右邊', '右邊': '左邊'}.get(d, '旁邊') }這一格裡的勾選項目"
                           if lab is not None else f"「{label}」的勾選項目")
                lines.append(f"要判斷的位置是一格裡的一行，這一行寫著：{own}")
                if lab is not None:
                    lines.append(f"標籤「{label}」寫在這一格的{d}（那格寫著：{cell_text(lab)}）")
            if len(ql) > 1:
                lines.append("同一題接續的幾行：" + "／".join(ql[1:]))
            rest = [x.strip() for i, x in enumerate(t.paragraphs)
                    if x.strip() and not (w.paragraph <= i < w.paragraph + len(ql))]
            if rest:
                if any(re.match(r"^[\(（][A-Za-z][\)）]", x) for x in rest):
                    lines.append("（同一格裡還有其他題目，沒有列出）")
                else:
                    more = " / ".join(rest)
                    lines.append("同一格的其他內容：" + (more if len(more) <= 80 else more[:80] + "…"))
        else:                                 # 整格
            lab = doc.resolve(c.label_node) if c.label_node else None
            if lab is None or not hasattr(lab, "paragraphs"):
                lab = _find_label_cell(tab, t, label)
            d = _where_rel(t, lab) if lab is not None else None
            parents = []
            for pp in c.parents:
                pc = doc.resolve(pp.node) if pp.node else None
                if pc is not None and hasattr(pc, "paragraphs") and pc is not t:
                    pd = _where_rel(t, pc)
                    parents.append((pp.label, "這一列左側的列標題" if pd == "左邊" else
                                    "這一欄上方的欄標題" if pd == "上方" else "上層標題"))
            own = cell_text(t, None)
            where = {"上方": "下方", "左邊": "右邊", "右邊": "左邊"}.get(d, "旁邊")
            prefix = "".join(f"「{n}」" for n, _ in parents)
            subject = (f"{prefix + '這一列、' if prefix else ''}標籤「{label}」{where}的這一格" if lab is not None
                       else f"「{label}」這一格")
            if own == "（沒有文字）":
                lines.append("要判斷的位置是一個格子，格內沒有預先印好的文字")
            else:
                lines.append(f"要判斷的位置是一個格子，格內預先印好的文字：{own}")
            if diag(t):
                lines.append(SLASH)
            if lab is not None:
                lines.append(f"標籤「{label}」寫在這一格的{d}（那格寫著：{cell_text(lab)}）")
            for n, role in parents:
                lines.append(f"「{n}」是{role}")
            if c.children:
                lines.append("這一格所在的表格欄標題：" + "、".join(ch.label for ch in c.children))
        nb = [("左邊", tab.left_of(t)), ("右邊", tab.right_of(t)), ("上方", tab.above(t)), ("下方", tab.below(t))]
        nbs = []
        for k, v in nb:
            txt = cell_text(v)
            if v is not None and diag(v):
                txt += "（畫了對角斜線）"
            nbs.append(f"{k}：{txt}")
        lines.append("四周的格子（其他欄位或標題，只供判斷版面）：" + "；".join(nbs))
        return {"subject": subject, "lines": lines}
    b = w.node if w is not None else None
    bi = doc.block_index(b) if b is not None else None

    def para(i):
        if i is None or not 0 <= i < len(doc.blocks):
            return "（沒有）"
        x = doc.blocks[i]
        return (x.text.strip() or "（空白段落）") if isinstance(x, Paragraph) else "（表格）"
    own = b.text.strip() if b is not None else ""
    lines.append(f"要判斷的位置是表格外的一段文字：{own}")
    lines.append(f"上一段：{para(bi - 1 if bi is not None else None)}；下一段：{para(bi + 1 if bi is not None else None)}")
    return {"subject": f"「{label}」這一段", "lines": lines}


# ================================================================ 上層標題、標籤那一列

def header_chain(doc: Document, c: FieldCandidate) -> dict | None:
    """同一欄往上、同一列往左的格子文字（由遠到近）。遇到長文字（內容，不是標題）就停。"""
    w = doc.where(c.location.node)
    if w is None or w.cell is None or w.table is None or w.paragraph is not None:
        return None
    t, tab = w.cell, w.table

    def walk(cells):
        out, seen = [], {id(t)}
        for x in cells:
            if x is None or id(x) in seen:
                continue
            seen.add(id(x))
            txt = re.sub(r"\s+", " ", cell_text(x, None).replace(" / ", "")).strip()
            txt = re.sub(r"(?<=[一-鿿]) (?=[一-鿿(（])", "", txt)
            if txt in ("（沒有文字）", "（沒有格子）"):
                continue
            if len(norm(txt)) > 16:
                break
            out.append(txt)
            if len(out) >= 3:
                break
        return list(reversed(out))
    up = walk(tab.cell_at(r, t.col) for r in range(t.row - 1, -1, -1))
    left = walk(tab.cell_at(t.row, k) for k in range(t.col - 1, -1, -1))
    return {"up": up, "left": left}


def chain_lines(doc: Document, c: FieldCandidate, label: str) -> list[str]:
    """只給標籤所在方向的那一串：標籤在上方 → 同一欄往上；標籤在左邊 → 同一列往左。label 是題目中的標籤（含上層）。"""
    ch = header_chain(doc, c)
    if not ch:
        return []
    key = norm(label.split("－")[-1])
    hit = lambda xs: bool(xs) and bool(key) and (key in norm(xs[-1]) or norm(xs[-1]) in key)  # noqa: E731
    ch = {"up": ch["up"] if hit(ch["up"]) else [], "left": ch["left"] if hit(ch["left"]) else []}
    ch = {k: [clean(x) for x in v] for k, v in ch.items()}
    if not (ch["up"] or ch["left"]) or max(len(ch["up"]), len(ch["left"])) < 2:
        return []                       # 只有標籤自己，沒有上層標題
    out = []
    if ch["up"]:
        out.append("這一格往上，同一欄的格子由上到下依序寫著：" + "、".join(f"「{x}」" for x in ch["up"]))
    if ch["left"]:
        out.append("這一格往左，同一列的格子由左到右依序寫著：" + "、".join(f"「{x}」" for x in ch["left"]))
    return out


def label_row(doc: Document, c: FieldCandidate) -> list[str] | None:
    """標籤在上方時，標籤所在那一列由左到右的各格文字（簽核欄的證據：一排職稱）。"""
    w = doc.where(c.location.node)
    if w is None or w.cell is None or w.table is None or w.paragraph is not None or w.cell.row == 0:
        return None
    t, tab = w.cell, w.table
    lab = tab.cell_at(t.row - 1, t.col)
    if lab is None or lab is t:
        return None
    key = norm(c.label.split("－")[-1])
    if not key or key not in norm(cell_text(lab, None)):
        return None
    out, prev = [], None
    for k in range(tab.n_cols):
        x = tab.cell_at(lab.row, k)
        if x is None or x is prev:
            continue
        prev = x
        txt = clean(cell_text(x, None).replace("\n", " "))
        out.append("（空白）" if txt == "（沒有文字）" else (txt if len(txt) <= 14 else txt[:14] + "…"))
    return out if len(out) >= 2 else None
