"""欄位在範本畫面上的位置：在 Word 範本上把每個位置（整格、段落或段落中的幾個字）塗上獨一的底色，
用 Word 匯出 PDF，再從 PDF 讀回每個底色的範圍。

底色不改變版面，所以讀回的範圍在原本（沒塗色）的 PDF 上也是同一個位置。
不靠文字比對，同一段文字出現好幾次、Word 與 PDF 閱讀順序不同都不影響。
"""
from __future__ import annotations

import copy
import itertools
import subprocess
import tempfile
from pathlib import Path

import docx
import pdfplumber
from docx.oxml.ns import qn

from aieip.core.parsers import docx_parser as P

W_SHD = qn("w:shd")
# 各屬性區塊中，shd 之後才能出現的元素（Word 會拒絕順序錯的檔案）
_AFTER = {
    P.W_RPR: ["fitText", "vertAlign", "rtl", "cs", "em", "lang", "eastAsianLayout", "specVanish", "oMath"],
    qn("w:pPr"): ["tabs", "suppressAutoHyphens", "kinsoku", "wordWrap", "overflowPunct", "topLinePunct",
                  "autoSpaceDE", "autoSpaceDN", "bidi", "adjustRightInd", "snapToGrid", "spacing", "ind",
                  "contextualSpacing", "mirrorIndents", "suppressOverlap", "jc", "textDirection", "textAlignment",
                  "textboxTightWrap", "outlineLvl", "divId", "cnfStyle", "rPr", "sectPr", "pPrChange"],
    P.W_TCPR: ["noWrap", "tcMar", "textDirection", "tcFitText", "vAlign", "hideMark", "headers", "cellIns",
               "cellDel", "cellMerge", "tcPrChange"],
}


def color(i: int) -> str:
    """第 i 個位置的底色（i < 128）。R、B 固定，G 編號。"""
    return f"FA{2 * i:02X}03"


def _index(rgb) -> int | None:
    if not isinstance(rgb, (tuple, list)) or len(rgb) != 3:
        return None
    r, g, b = (round(v * 255) for v in rgb)
    return g // 2 if r == 250 and b == 3 and g % 2 == 0 else None


def _pr(el, tag):
    pr = el.find(tag)
    if pr is None:
        pr = el.makeelement(tag, {})        # pPr、rPr、tcPr 都必須是第一個子元素
        el.insert(0, pr)
    return pr


def _shade(el, pr_tag: str, fill: str) -> None:
    pr = _pr(el, pr_tag)
    for old in pr.findall(W_SHD):
        pr.remove(old)
    shd = pr.makeelement(W_SHD, {qn("w:val"): "clear", qn("w:color"): "auto", qn("w:fill"): fill})
    after = {qn(f"w:{t}") for t in _AFTER[pr_tag]}
    for i, child in enumerate(pr):
        if child.tag in after:
            pr.insert(i, shd)
            return
    pr.append(shd)


# ---------------------------------------------------------------- 找到 Word 元素（與解析器同樣的編號方式）

def _blocks(d) -> list:
    out = []
    for el in P._iter_block_elements(d.element.body):
        if el.tag == P.W_P:
            if P.paragraph_text(el).strip():
                out.append(el)
        elif el.tag == P.W_TBL:
            t = P.parse_table(el)
            if t.n_rows and t.n_cols:
                out.append(el)
    return out


def loc_dict(doc, loc) -> dict | None:
    """欄位位置（文件樹路徑）→ mark() 用的 {block, row, col, paragraph, span}（block 為 Document.blocks 的索引）。
    巢狀表格中的位置不支援（回傳 None）。"""
    w = doc.where(loc.node) if loc is not None else None
    if w is None or w.block is None:
        return None
    if w.table is not None and w.table is not w.block:
        return None
    bi = doc.block_index(w.block)
    if bi is None:
        return None
    span = list(loc.span) if loc.span else None
    if w.cell is not None:
        return {"block": bi, "row": w.cell.row, "col": w.cell.col, "paragraph": w.paragraph, "span": span}
    return {"block": bi, "row": None, "col": None, "paragraph": None, "span": span}


def _cells(tbl, row: int, col: int) -> list:
    """(row, col) 這一格的 tc；縱向合併時包含下面接續的 tc。"""
    found = []
    for r_idx, tr in enumerate(P._iter_rows(tbl)):
        c = 0
        trpr = tr.find(P.W_TRPR)
        if trpr is not None:
            c += P._int_val(trpr.find(P.W_GRIDBEFORE), 0)
        for tc in P._iter_cells(tr):
            tcpr = tc.find(P.W_TCPR)
            span = max(1, P._int_val(tcpr.find(P.W_GRIDSPAN), 1)) if tcpr is not None else 1
            vm = tcpr.find(P.W_VMERGE) if tcpr is not None else None
            cont = vm is not None and (vm.get(P.W_VAL) or "continue") == "continue"
            if c == col and (r_idx == row or (found and r_idx > row and cont)):
                found.append(tc)
            elif c == col and found and r_idx > row and not cont:
                return found
            c += span
    return found


def _paragraphs(parent) -> list:
    """格內的段落（與解析器 _cell_children 同樣的編號：只算段落，巢狀表格另成節點；內容控制項展開）。"""
    out = []
    for el in parent.iterchildren():
        if el.tag == P.W_P:
            out.append(el)
        elif el.tag == P.W_SDT and el.find(P.W_SDT_CONTENT) is not None:
            out += _paragraphs(el.find(P.W_SDT_CONTENT))
    return out


def _paragraph(tc, k: int):
    """格內第 k 段（0 起算）；不存在時回傳 None。"""
    ps = _paragraphs(tc)
    return ps[k] if 0 <= k < len(ps) else None


def _explode(p) -> None:
    """把含好幾段內容（文字、tab、符號…）的 run 拆成每段一個 run，格式相同。版面不變，塗色才能只塗到其中一段。"""
    for r in list(p.iter(P.W_R)):
        if P._inside(r, P.W_TXBX, p) or P._inside(r, P.W_DEL, p):
            continue
        kids = [c for c in r.iterchildren() if c.tag != P.W_RPR]
        if len(kids) <= 1:
            continue
        rpr = r.find(P.W_RPR)
        for c in kids:
            nr = r.makeelement(P.W_R, dict(r.attrib))
            if rpr is not None:
                nr.append(copy.deepcopy(rpr))
            nr.append(c)
            r.addprevious(nr)
        r.getparent().remove(r)


def _run_ranges(p) -> list[tuple]:
    """段落中每個 run 在 paragraph_text 結果中的範圍：(run, 起, 迄, 只有一段普通文字)。
    清單項目符號補上的勾選框（P.list_prefix）不屬於任何 run，各 run 從它後面開始算。"""
    out, n = [], 0
    for r in p.iter(P.W_R):
        if P._inside(r, P.W_TXBX, p) or P._inside(r, P.W_DEL, p):
            continue
        tmp = p.makeelement(P.W_P, {})
        tmp.append(copy.deepcopy(r))
        t = P.paragraph_text(tmp)
        kids = [c for c in r.iterchildren() if c.tag != P.W_RPR]
        simple = len(kids) == 1 and kids[0].tag == P.W_T and len(kids[0].text or "") == len(t)
        out.append((r, n, n + len(t), simple))
        n += len(t)
    shift = len(P.paragraph_text(p)) - n
    return [(r, s + shift, e + shift, simple) for r, s, e, simple in out] if shift > 0 else out


def _shade_span(p, a: int, b: int, fill: str) -> None:
    _explode(p)
    for r, s, e, simple in _run_ranges(p):
        if e <= a or s >= b:
            continue
        if simple and (s < a or e > b):
            t = r.find(P.W_T).text
            cuts = [0, max(a - s, 0), min(b - s, len(t)), len(t)]
            for x, y in itertools.pairwise(cuts):
                if x == y:
                    continue
                nr = copy.deepcopy(r)
                wt = nr.find(P.W_T)
                wt.text = t[x:y]
                wt.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                r.addprevious(nr)
                if (x, y) == (cuts[1], cuts[2]):
                    _shade(nr, P.W_RPR, fill)
            r.getparent().remove(r)
        else:
            _shade(r, P.W_RPR, fill)


def mark(src: Path, dst: Path, locations: list[dict | None]) -> None:
    """locations[i]：block、row、col、paragraph、span（同 Location）；None 表示不塗。第 i 個位置塗 color(i)。"""
    d = docx.Document(str(src))
    with P.bullet_context(d):
        _mark(d, locations)
    d.save(str(dst))


def _mark(d, locations: list[dict | None]) -> None:
    blocks = _blocks(d)
    for i, L in enumerate(locations):
        if L is None:
            continue
        fill = color(i)
        el = blocks[L["block"]]
        if el.tag == P.W_TBL:
            tcs = _cells(el, L["row"], L["col"])
            p = _paragraph(tcs[0], L["paragraph"]) if tcs and L.get("paragraph") is not None else None
            if p is None:
                for tc in tcs:
                    _shade(tc, P.W_TCPR, fill)
                continue
        else:
            p = el
        span = L.get("span")
        if span and span[1] > span[0]:
            _shade_span(p, span[0], span[1], fill)
        else:
            _shade(p, qn("w:pPr"), fill)


def export_pdf(src: Path, dst: Path) -> None:
    """用 Word 把 docx 匯出成 PDF（Windows，需要安裝 Word）。"""
    ps = (f"$w = New-Object -ComObject Word.Application; $w.Visible = $false; $w.DisplayAlerts = 0; "
          f"try {{ $d = $w.Documents.Open('{src}', $false, $true); $d.ExportAsFixedFormat('{dst}', 17); "
          f"$d.Close(0) }} finally {{ $w.Quit() }}")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, capture_output=True, timeout=300)


def boxes(pdf: Path) -> dict[int, tuple[int, list[float]]]:
    """PDF 中每個底色的範圍：{位置編號: (頁, [x0, top, x1, bottom])}。同一位置跨好幾塊時取聯集（只取第一頁）。"""
    out: dict[int, tuple[int, list[float]]] = {}
    with pdfplumber.open(pdf) as doc:
        for pno, page in enumerate(doc.pages):
            for o in page.rects + page.curves:
                i = _index(o.get("non_stroking_color")) if o.get("fill") else None
                if i is None:
                    continue
                b = [o["x0"], o["top"], o["x1"], o["bottom"]]
                if i in out and out[i][0] == pno:
                    ob = out[i][1]
                    b = [min(b[0], ob[0]), min(b[1], ob[1]), max(b[2], ob[2]), max(b[3], ob[3])]
                elif i in out:
                    continue
                out[i] = (pno, [round(v, 1) for v in b])
    return out


def same_layout(a: Path, b: Path, tol: float = 1.0) -> bool:
    """兩份 PDF 的字相同、每個字的位置相差不超過 tol pt。"""
    with pdfplumber.open(a) as x, pdfplumber.open(b) as y:
        if len(x.pages) != len(y.pages):
            return False
        for p, q in zip(x.pages, y.pages):
            if len(p.chars) != len(q.chars):
                return False
            for c, d in zip(p.chars, q.chars):
                if c["text"] != d["text"] or abs(c["x0"] - d["x0"]) > tol or abs(c["top"] - d["top"]) > tol:
                    return False
    return True


def locate_all(src: Path, locations: list[dict], clean_pdf: Path, fallback: bool = True
               ) -> tuple[dict[int, tuple[int, list[float]]], bool]:
    """把 src 原樣匯出到 clean_pdf（畫面用這份），再塗色 → 匯出 → 讀回。
    fallback：段落中的幾個字讀不到時（例如只有行尾空白，Word 不畫底色），改塗整段再讀一次。
    回傳（{位置編號: (頁, 框)}，讀不到的位置不在其中；塗色版和原樣的版面是否都相同）。"""
    export_pdf(Path(src).resolve(), clean_pdf.resolve())
    found, same = {}, True
    todo = list(locations)
    for _ in range(2 if fallback else 1):
        with tempfile.TemporaryDirectory() as tmp:
            m, pdf = Path(tmp) / "marked.docx", Path(tmp) / "marked.pdf"
            mark(src, m, todo)
            export_pdf(m.resolve(), pdf.resolve())
            got = boxes(pdf)
            same = same and same_layout(pdf, clean_pdf)
        found.update({i: b for i, b in got.items() if todo[i] is not None})
        todo = [{**L, "span": None} if L and L.get("span") and i not in found else None for i, L in enumerate(locations)]
        if not any(todo):
            break
    return found, same
