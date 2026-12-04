"""從填好的文件取值：空白範本＋覆核完成的欄位（FormSchema）＋填好的文件 → 審核用的 FilledForm。

做法：填好的文件是在空白範本上填字，所以拿範本和填好的文件逐段比對，「多出來的字」就是填的值。
1. 位置對應：範本的段落／表格依順序對到填好的文件；表格的列、儲存格內的段落也一樣。
   填寫時常會多出段落（多行的說明）或多出明細表的列，所以不是直接用索引，而是依文字對應：
   範本有文字的段落（標籤）要在對應的段落裡找得到大部分的字；範本空白的段落（填寫區）依前後位置對應。
2. 依欄位位置取值：
   - 整格（標籤右側／下方的空白格、「Project:」這類標籤與填寫區同格）：整格比對，取多出來的字。
   - 段落中的一段（「RFI No.: ______」的底線）：只取這段範圍內多出來或取代掉的字。
   - 冒號結尾的提示句（「一、申請事由：」）：提示句後面多出來的字，加上接在後面、範本沒有的段落。
   - 預留文字（「收件者姓名」）：整段被換掉才算有填。
   - 選項（□A □B）、單一勾選框：方框被換成其他符號（■ ☑ ✓ V X）、或方框旁多了這些符號 → 有勾。
   - 勾選格在儲存格（每個選項各一格、□ 在選項左側的格子）：那一格有填任何符號 → 有勾。
   - 明細表：表頭和下一個標籤列之間的每一列（可能比範本多），整列空白的略過。
   - PDF：欄位框內多出來的字；有表單欄位（AcroForm）時直接用欄位的值。
3. 找不到位置、單選題勾了多個、PDF 的勾選看不出來 → 在 notes 寫明，交給使用者在核對畫面修改。
"""
from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from .audit.models import FieldValue, FilledForm
from .ir import Cell, Document, Paragraph, Table
from .models import Location
from .schema import Field, FormSchema, detail_columns
from .text_utils import BLANK_CHARS, CHECK_MARKS, clean_label, normalize_marks

UNCHECKED = set(CHECK_MARKS) - {"☑", "☒"} | {"[", "]"}
STRIP = BLANK_CHARS + "：:"
MATCH_MIN = 0.6           # 範本有文字的段落：至少這個比例的字要在對應的段落裡找得到
BLANK_SCORE = 0.05        # 範本空白的段落：可以對到任何段落（分數低，有標籤的段落優先對）


# ================================================================ 文字比對

def _norm(s: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", s).lower() if ch.isalnum())


def _ink(s: str) -> bool:
    """有沒有實際寫字或打勾（空白、底線、未勾的方框不算）。"""
    return any(ch not in BLANK_CHARS and ch not in UNCHECKED and not ch.isspace() for ch in s)


def _clean(s: str) -> str:
    s = re.sub(r"[_＿]{2,}", " ", s)
    s = re.sub(r"[ \t　]+", " ", s)
    return "\n".join(line.strip(STRIP) for line in s.splitlines()).strip(STRIP + "\n")


class TextDiff:
    """範本文字 t → 填好的文字 f。"""

    def __init__(self, t: str, f: str):
        self.t, self.f = t, f
        self.ops = SequenceMatcher(None, t, f, autojunk=False).get_opcodes()

    def added(self, s: int | None = None, e: int | None = None) -> str:
        """範本 t[s:e] 範圍內（含兩端的插入）多出來或取代成的文字。"""
        s = 0 if s is None else s
        e = len(self.t) if e is None else e
        # 填寫範圍延伸到相鄰的空白與底線（緊接著冒號打字、或打在底線後面也算）
        while s > 0 and self.t[s - 1] in BLANK_CHARS:
            s -= 1
        while e < len(self.t) and self.t[e] in BLANK_CHARS:
            e += 1
        out = []
        for tag, i1, i2, j1, j2 in self.ops:
            if tag == "equal" or tag == "delete":
                continue
            if tag == "insert":
                if s <= i1 <= e:
                    out.append(self.f[j1:j2])
            elif i1 < e and i2 > s or (s == e and i1 <= s <= i2):
                out.append(self.f[j1:j2])
        return "".join(out)


def _match_score(t: str, f: str) -> float | None:
    """範本段落 t 對到填好的段落 f 的分數；None 表示不能對。"""
    tn = _norm(t)
    if not tn:
        return BLANK_SCORE
    fn = _norm(f)
    if not fn:
        return None
    sm = SequenceMatcher(None, tn, fn, autojunk=False)
    if sm.real_quick_ratio() * (len(tn) + len(fn)) / 2 < MATCH_MIN * len(tn):
        return None
    got = sum(b.size for b in sm.get_matching_blocks()) / len(tn)
    return got if got >= MATCH_MIN else None


def align(tpl: list[str | None], fil: list[str | None]) -> dict[int, int]:
    """依順序對應範本與填好的段落（或表格的列）：總分最高、不交叉。
    None 代表表格：只能對到表格（依出現順序）。回傳 {範本索引: 填好的索引}。"""
    n, m = len(tpl), len(fil)

    def score(i: int, j: int) -> float | None:
        a, b = tpl[i], fil[j]
        if a is None or b is None:
            return 1.0 if a is None and b is None else None
        return _match_score(a, b)

    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    move = [[0] * (m + 1) for _ in range(n + 1)]      # 0 對應、1 略過範本、2 略過填好的
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            cand = [(best[i + 1][j], 1), (best[i][j + 1], 2)]
            s = score(i, j)
            if s is not None:
                cand.append((best[i + 1][j + 1] + s, 0))
            best[i][j], move[i][j] = max(cand, key=lambda x: (x[0], -x[1]))
    out, i, j = {}, 0, 0
    while i < n and j < m:
        mv = move[i][j]
        if mv == 0:
            out[i] = j
            i, j = i + 1, j + 1
        elif mv == 1:
            i += 1
        else:
            j += 1
    return out


# ================================================================ Word／Excel 的位置對應

@dataclass
class _Pos:
    """欄位位置在範本中的頂層區塊、儲存格（列、欄）、格內第幾段。"""
    block: int | None
    row: int | None = None
    col: int | None = None
    paragraph: int | None = None
    span: tuple[int, int] | None = None


class _NestedTable(ValueError):
    pass


def _pos(doc: Document, loc: Location | None) -> _Pos:
    w = doc.where(loc.node) if loc is not None else None
    if w is None or w.block is None:
        return _Pos(None)
    bi = doc.block_index(w.block)
    if w.table is not None and w.table is not w.block:
        raise _NestedTable("巢狀表格中的欄位目前無法自動取值")
    if w.cell is not None:
        return _Pos(bi, w.cell.row, w.cell.col, w.paragraph, loc.span)
    return _Pos(bi, span=loc.span)


def _row_text(t: Table, r: int) -> str:
    return " ".join(c.text for c in t.row_cells(r))


@dataclass
class _Ctx:
    tpl: Document
    fil: Document
    blocks: dict[int, int] = field(default_factory=dict)
    rows: dict[int, dict[int, int]] = field(default_factory=dict)

    def __post_init__(self):
        key = lambda b: None if isinstance(b, Table) else b.text  # noqa: E731
        self.blocks = align([key(b) for b in self.tpl.blocks], [key(b) for b in self.fil.blocks])

    def table_pair(self, bi: int) -> tuple[Table, Table, dict[int, int]] | None:
        bf = self.blocks.get(bi)
        if bf is None:
            return None
        t, f = self.tpl.blocks[bi], self.fil.blocks[bf]
        if not isinstance(t, Table) or not isinstance(f, Table):
            return None
        if bi not in self.rows:
            self.rows[bi] = align([_row_text(t, r) for r in range(t.n_rows)],
                                  [_row_text(f, r) for r in range(f.n_rows)])
        return t, f, self.rows[bi]

    def cells(self, bi: int, row: int, col: int) -> tuple[Cell, Cell] | None:
        p = self.table_pair(bi)
        if p is None:
            return None
        t, f, rmap = p
        tc = t.cell_at(row, col)
        if tc is None or tc.row not in rmap:
            return None
        fc = f.cell_at(rmap[tc.row], tc.col)
        return (tc, fc) if fc is not None else None


def _paras(c: Cell) -> list[str]:
    return c.paragraphs or [c.text]


# ================================================================ 取值

@dataclass
class Extracted:
    form: FilledForm
    notes: dict[str, str] = field(default_factory=dict)     # 欄位 id → 取值說明（找不到位置、需要確認…）


def _boxes(t: str, s: int, e: int) -> list[tuple[int, int]]:
    """t[s:e] 中的勾選框位置（含「[   ]」的寫法）：[(起點, 終點)]。"""
    nt = normalize_marks(t)
    out = []
    for k in range(s, min(e, len(nt))):
        if nt[k] in CHECK_MARKS:
            end = t.index("]", k) + 1 if t[k] == "[" and "]" in t[k:e] else k + 1
            out.append((k, end))
    return out


def _checked(diff: TextDiff, box: tuple[int, int]) -> bool:
    return _ink(diff.added(*box))


def _choice_value(f: Field, picked: list[str], notes: list[str]) -> Any:
    if f.multiple:
        return picked or None
    if len(picked) > 1:
        notes.append(f"單選題勾了 {len(picked)} 個選項：{'、'.join(picked)}")
        return picked
    return picked[0] if picked else None


def _inline_choice(f: Field, t: str, diff: TextDiff, notes: list[str]) -> Any:
    s, e = (f.location.span if f.location else None) or (0, len(t))
    boxes = _boxes(t, s, e)
    if f.type == "checkbox":
        if not boxes:
            notes.append("範本中找不到勾選框")
            return None
        return True if _checked(diff, boxes[0]) else None
    picked = []
    for i, box in enumerate(boxes):
        nxt = boxes[i + 1][0] if i + 1 < len(boxes) else e
        after = clean_label(t[box[1]:nxt])
        opt = next((o for o in f.options if o and (after.startswith(o) or o in after)), None)
        if opt is None and len(boxes) == len(f.options):
            opt = f.options[i]
        if opt is not None and _checked(diff, box):
            picked.append(opt)
    return _choice_value(f, picked, notes)


def _cell_choice(ctx: _Ctx, f: Field, notes: list[str]) -> Any:
    """勾選格在儲存格：每個選項一格（在同一列）、□ 在選項左側（T8）、分組列左側的勾選格（T9）。"""
    L = _pos(ctx.tpl, f.location)
    p = ctx.table_pair(L.block)
    if p is None:
        notes.append("填好的文件中找不到這個表格")
        return None
    t, fil, rmap = p

    def ink_at(c: Cell) -> bool | None:
        if c.row not in rmap:
            return None
        fc = fil.cell_at(rmap[c.row], c.col)
        return None if fc is None else _ink(fc.text)

    if f.type == "checkbox":
        c = t.cell_at(L.row, L.col)
        got = ink_at(c) if c is not None else None
        if got is None:
            notes.append("填好的文件中找不到這一格")
        return True if got else None
    boxes: list[tuple[str, Cell]] = []
    if f.detected_by == "T5":
        blanks = [c for c in t.row_cells(L.row) if c.col >= L.col and not _norm(c.text)]
        boxes = list(zip(f.options, blanks))
    else:
        for opt in f.options:
            for r in range(L.row, min(L.row + 6, t.n_rows)):
                oc = next((c for c in t.row_cells(r) if c.col > L.col - 1 and clean_label(c.text) == opt), None)
                if oc is not None:
                    left = t.left_of(oc)
                    if left is not None:
                        boxes.append((opt, left))
                    break
    if len(boxes) < len(f.options):
        notes.append("有些選項在範本中找不到勾選格")
    picked = [opt for opt, c in boxes if ink_at(c)]
    return _choice_value(f, picked, notes)


def _detail_table(ctx: _Ctx, f: Field, notes: list[str]) -> list[dict] | None:
    L = _pos(ctx.tpl, f.location)
    p = ctx.table_pair(L.block)
    if p is None:
        notes.append("填好的文件中找不到這個表格")
        return None
    t, fil, rmap = p
    end = L.row + (f.blank_rows or 1)
    head = max((rmap[r] for r in range(L.row) if r in rmap), default=-1)
    # 資料區之後第一個有文字的列（標籤列）；沒有 → 到表格結尾
    after = next((rmap[r] for r in range(end, t.n_rows) if r in rmap and _norm(_row_text(t, r))), fil.n_rows)
    cols = [(name, _pos(ctx.tpl, ch.location).col) for ch, name in detail_columns(f)]
    rows = []
    for r in range(head + 1, after):
        row = {}
        for name, col in cols:
            c = fil.cell_at(r, col) if col is not None else None
            row[name] = _clean(c.text) if c is not None and c.row == r else ""     # 上方合併下來的格子不算
        if any(v for v in row.values()):
            rows.append(row)
    return rows


def _prompt_value(f: Field, tp: list[str | None], fp: list[str | None], pi: int, notes: list[str]) -> str:
    """冒號結尾的提示句：提示句後面多出來的字＋接在後面、範本沒有的段落（到下一個有文字的範本段落或表格為止）。"""
    pmap = align(tp, fp)
    if pi not in pmap:
        notes.append("填好的文件中找不到提示句")
        return ""
    j = pmap[pi]
    s = f.location.span[0] if f.location and f.location.span else len(tp[pi])
    parts = [TextDiff(tp[pi], fp[j]).added(s, len(tp[pi]))]
    nxt = next((pmap[i] for i in range(pi + 1, len(tp)) if i in pmap and (tp[i] is None or _norm(tp[i]))),
               len(fp))
    end = next((k for k in range(j + 1, nxt) if fp[k] is None), nxt)       # 遇到表格就停
    parts += fp[j + 1:end]
    return _clean("\n".join(x for x in parts if x.strip()))


def _container(ctx: _Ctx, f: Field) -> tuple[list[str], list[str]] | None:
    """欄位所在的「段落序列」：表格儲存格內的段落，或整份文件的段落（表格以 None 佔位）。"""
    L = _pos(ctx.tpl, f.location)
    tb = ctx.tpl.blocks[L.block]
    if isinstance(tb, Table):
        pair = ctx.cells(L.block, L.row, L.col)
        if pair is None:
            return None
        return _paras(pair[0]), _paras(pair[1])
    key = lambda b: None if isinstance(b, Table) else b.text  # noqa: E731
    return [key(b) for b in ctx.tpl.blocks], [key(b) for b in ctx.fil.blocks]


def _field_value(ctx: _Ctx, f: Field, notes: list[str]) -> Any:
    L = _pos(ctx.tpl, f.location)
    if L.block is None or L.block >= len(ctx.tpl.blocks):
        notes.append("欄位沒有範本位置（手動框選），請手動填值")
        return None
    if f.type == "detail_table":
        return _detail_table(ctx, f, notes)
    tb = ctx.tpl.blocks[L.block]
    if isinstance(tb, Table) and L.paragraph is None and (
            f.detected_by in ("T5", "T8", "T9") or (f.type in ("choice", "checkbox") and L.span is None)):
        return _cell_choice(ctx, f, notes)
    # 冒號結尾的提示句：填寫區在提示句之後（同一段後面或接下來的段落）。
    # 手動新增的欄位依標籤找到提示句時，位置是段落結尾的長度 0 區段（core/detect/locate.py）
    manual_prompt = f.detected_by == "manual" and L.span is not None and L.span[0] == L.span[1]
    if f.detected_by == "I6" or manual_prompt:
        cont = _container(ctx, f)
        if cont is None:
            notes.append("填好的文件中找不到這個位置")
            return None
        tp, fp = cont
        pi = L.paragraph if isinstance(tb, Table) else L.block
        if pi is None:                                  # 整格（「Resource requirements」下方留白）
            return _clean(TextDiff("\n".join(tp), "\n".join(fp)).added())
        return _prompt_value(f, tp, fp, pi, notes)
    # 其他：在所在的那一段（或整格）比對
    if isinstance(tb, Table):
        pair = ctx.cells(L.block, L.row, L.col)
        if pair is None:
            notes.append("填好的文件中找不到這一格")
            return None
        tc, fc = pair
        if L.paragraph is None:
            t, fx = tc.text, fc.text
        else:
            tp, fp = _paras(tc), _paras(fc)
            pmap = align(tp, fp)
            if L.paragraph not in pmap:
                notes.append("填好的文件中找不到這一段")
                return None
            t, fx = tp[L.paragraph], fp[pmap[L.paragraph]]
    else:
        bf = ctx.blocks.get(L.block)
        fb = ctx.fil.blocks[bf] if bf is not None else None
        if not isinstance(fb, Paragraph):
            notes.append("填好的文件中找不到這一段")
            return None
        t, fx = tb.text, fb.text
    diff = TextDiff(t, fx)
    if f.type in ("choice", "checkbox"):
        return _inline_choice(f, t, diff, notes)
    if f.detected_by == "T7" and L.span is None:      # 預留文字：整段換掉才算有填
        return _clean(fx) if _norm(fx) != _norm(t) else ""
    s, e = L.span if L.span else (None, None)
    return _clean(diff.added(s, e))


# ================================================================ PDF

def _pdf_widgets(data: bytes) -> list[tuple[int, tuple[float, float, float, float], Any]]:
    """PDF 表單欄位（AcroForm）的值：[(頁, (x0, top, x1, bottom), 值)]。"""
    from pypdf import PdfReader
    out = []
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception:  # noqa: BLE001 - 壞檔交給 pdfplumber 報錯
        return out
    for pno, page in enumerate(reader.pages):
        h = float(page.mediabox.height)
        for a in page.get("/Annots") or []:
            a = a.get_object()
            if a.get("/Subtype") != "/Widget" or "/Rect" not in a:
                continue
            v = a.get("/V", a.get("/Parent", {}).get_object().get("/V") if "/Parent" in a else None)
            if v is None:
                continue
            x0, y0, x1, y1 = (float(x) for x in a["/Rect"])
            val: Any = str(v)
            if str(v).startswith("/"):
                val = None if str(v) in ("/Off", "/No") else True
            out.append((pno, (min(x0, x1), h - max(y0, y1), max(x0, x1), h - min(y0, y1)), val))
    return out


def _overlap(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    area = (a[2] - a[0]) * (a[3] - a[1])
    return w * h / area if area > 0 else 0.0


def _extract_pdf(schema: FormSchema, template: bytes, filled: bytes, doc_id: str) -> Extracted:
    import pdfplumber
    widgets = _pdf_widgets(filled)
    values, notes = [], {}
    with pdfplumber.open(io.BytesIO(template)) as tp, pdfplumber.open(io.BytesIO(filled)) as fp:
        def text(pdf, page, bbox):
            if page >= len(pdf.pages):
                return None
            pg = pdf.pages[page]
            x0, top, x1, bottom = bbox
            box = (max(0, x0), max(0, top), min(pg.width, x1), min(pg.height, bottom))
            return pg.within_bbox(box).extract_text() or ""

        for f, label in schema.value_fields():
            n: list[str] = []
            L = f.location or Location()
            val: Any = None
            if L.bbox is None or L.page is None:
                n.append("欄位沒有頁面位置，請手動填值")
            else:
                w = [x for x in widgets if x[0] == L.page and _overlap(x[1], L.bbox) > 0.3]
                if w:
                    val = w[0][2] if f.type != "text" or isinstance(w[0][2], str) else None
                    if f.type == "choice" and isinstance(val, str) and val.startswith("/"):
                        val = val[1:]
                elif f.type in ("choice", "checkbox", "detail_table"):
                    n.append("PDF 的勾選與明細表目前無法自動取值，請手動填值")
                else:
                    t, fx = text(tp, L.page, L.bbox), text(fp, L.page, L.bbox)
                    if fx is None:
                        n.append("填好的文件頁數比範本少，找不到這一頁")
                    else:
                        val = _clean(TextDiff(t or "", fx).added())
            values.append(_field_value_obj(f, label, val))
            if n:
                notes[f.id] = "；".join(n)
    return Extracted(FilledForm(doc_id=doc_id, form_type=schema.name, fields=values), notes)


# ================================================================ 進入點

AUDIT_TYPE = {"detail_table": "table"}


def _field_value_obj(f: Field, label: str, val: Any) -> FieldValue:
    """取到的值。id 是欄位的流水號（審核規則用它），label 是路徑文字（例如「收件者／公司名稱」）。"""
    typ = "multi_choice" if f.type == "choice" and f.multiple else AUDIT_TYPE.get(f.type, f.type)
    if isinstance(val, str) and not val.strip():
        val = None
    raw = ""
    if f.type == "checkbox":
        raw = "已勾選" if val else "未勾選"
    return FieldValue(id=f.id, label=label, type=typ, value=val, raw_text=raw)


def extract_values(schema: FormSchema, template: Document | bytes, filled: Document | bytes,
                   doc_id: str = "") -> Extracted:
    """依覆核完成的欄位，從填好的文件取值。Word／Excel 傳解析後的 Document；PDF 傳原檔 bytes（範本、填好的）。"""
    if schema.source_format == "pdf":
        if not isinstance(template, bytes) or not isinstance(filled, bytes):
            raise TypeError("PDF 要傳範本與填好的文件原檔（bytes）")
        return _extract_pdf(schema, template, filled, doc_id)
    if isinstance(template, bytes) or isinstance(filled, bytes):
        raise TypeError("Word／Excel 要傳解析後的 Document")
    ctx = _Ctx(template, filled)
    values, notes = [], {}
    for f, label in schema.value_fields():
        n: list[str] = []
        try:
            val = _field_value(ctx, f, n)
        except _NestedTable as e:
            val = None
            n.append(str(e))
        except (IndexError, KeyError, ValueError) as e:      # 版面差太多：這一欄交給使用者
            val = None
            n.append(f"取值失敗（{type(e).__name__}）：{e}")
        values.append(_field_value_obj(f, label, val))
        if n:
            notes[f.id] = "；".join(n)
    return Extracted(FilledForm(doc_id=doc_id, form_type=schema.name, fields=values), notes)
