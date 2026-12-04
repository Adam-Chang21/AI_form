"""從填好的文件取值（aieip/core/extract.py）：在真實範本上用 python-docx 填值，再取回來比對。"""
from __future__ import annotations

import io

import docx
import pytest

from aieip.core.detect import detect_rules
from aieip.core.extract import TextDiff, align, extract_values
from aieip.core.parsers import parse, parse_bytes
from aieip.core.schema import build_schema
from aieip.tests.conftest import all_rules_config
from aieip.tools.evaluate import GOLDEN_DIR


def _set_para(p, text: str) -> None:
    """整段改寫（填表的人在 Word 裡直接改字的結果）。"""
    runs = p.runs
    if runs:
        runs[0].text = text
        for r in runs[1:]:
            r._r.getparent().remove(r._r)
    else:
        p.add_run(text)
    for sym in p._p.xpath(".//w:sym"):          # 符號字型的方框已改寫成文字
        sym.getparent().remove(sym)


def _para_text(p) -> str:
    from aieip.core.parsers.docx_parser import paragraph_text
    return paragraph_text(p._p)


def _replace(p, old: str, new: str) -> None:
    t = _para_text(p)
    assert old in t, (old, t)
    _set_para(p, t.replace(old, new, 1))


def _fill(path, edit) -> bytes:
    d = docx.Document(str(path))
    edit(d)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _values(name: str, edit, cfg: dict | None = None):
    path = GOLDEN_DIR / f"{name}.docx"
    tpl = parse(path)
    schema = build_schema(name, tpl, detect_rules(tpl, cfg))
    filled = parse_bytes(_fill(path, edit), f"{name}.docx")
    ex = extract_values(schema, tpl, filled, "doc-1")
    out = {}
    for f in ex.form.fields:                    # 以路徑文字查值（同名時取第一個）；id 是流水號
        out.setdefault(f.label, f.value)
    return out, ex


# ---------------------------------------------------------------- ECN（表格中的各種欄位）

def _ecn_edit(d):
    t = d.tables[0]
    t.cell(0, 1).paragraphs[0].text = "品保部"                       # 整格
    t.cell(0, 9).paragraphs[0].text = "2026/11/20"
    t.cell(3, 1).paragraphs[0].text = "更換電源模組供應商"
    q = t.cell(0, 14).paragraphs
    _replace(q[3], "□是", "☑是")
    _replace(t.cell(2, 1).paragraphs[0], "軟體變更：    ", "軟體變更：B   ")   # 同一段多個冒號填寫區
    ps = t.cell(4, 0).paragraphs
    i = next(k for k, p in enumerate(ps) if "變更說明" in p.text)
    ps[i + 1].insert_paragraph_before("原供應商停產，改用新供應商。")      # 提示句後面多一段
    for col, val in ((20, "PN-001"), (24, "100"), (28, "5000")):        # 明細表第一列
        t.cell(6, col).paragraphs[0].text = val


@pytest.fixture(scope="module")
def ecn():
    return _values("ECN", _ecn_edit)


class TestEcn:
    def test_whole_cells(self, ecn):
        v, _ = ecn
        assert (v["變更單位"], v["日期"], v["主旨"]) == ("品保部", "2026/11/20", "更換電源模組供應商")

    def test_inline_choice(self, ecn):
        v, _ = ecn
        assert v["問題F"] == "是"
        assert v["問題G"] is None                       # 沒勾

    def test_several_blanks_in_one_paragraph(self, ecn):
        v, _ = ecn
        assert v["等級／軟體變更"] == "B"
        assert v["等級／零件變更"] is None

    def test_prompt_followed_by_new_paragraph(self, ecn):
        v, _ = ecn
        assert v["變更說明"] == "原供應商停產，改用新供應商。"
        assert v["下游單位應注意事項"] is None

    def test_detail_table(self, ecn):
        v, _ = ecn
        assert v["物料庫存狀況"] == [{"成品/在製品/物料料號": "PN-001", "數量": "100", "金額": "5000"}]

    def test_unfilled_template_is_empty(self):
        v, ex = _values("ECN", lambda d: None)
        filled = {k: x for k, x in v.items() if x not in (None, [], "")}
        assert filled == {}
        assert not ex.notes

    def test_audit_types(self, ecn):
        _, ex = ecn
        types = {f.label: f.type for f in ex.form.fields}
        assert (types["物料庫存狀況"], types["主旨"], types["問題F"]) == ("table", "text", "choice")
        assert all(f.id.startswith("f") for f in ex.form.fields)          # id 是流水號


# ---------------------------------------------------------------- 段落中的底線、□ 在選項左側的格子

def test_underlines_in_paragraphs():
    def edit(d):
        p = next(p for p in d.paragraphs if p.text.startswith("RFI No"))
        t = _para_text(p)
        _set_para(p, t.replace("RFI No.:______________", "RFI No.:RFI-0042", 1))
    v, _ = _values("request-for-information-template-04", edit)
    assert v["RFI No"] == "RFI-0042"
    assert v["Date"] is None


def test_option_left_of_box_cells():
    def edit(d):
        t = d.tables[0]
        row = next(r for r in t.rows if any(c.text.strip() == "High" for c in r.cells))   # Change Priority 的第 2 列
        cells = row.cells
        k = next(i for i, c in enumerate(cells) if c.text.strip() == "High")
        cells[k - 1].paragraphs[0].text = "X"
    # 「Change Priority」由 T8（勾選格與選項分格，設定檔已停用）產生；這裡測擷取，所以全部規則都啟用
    v, ex = _values("request-for-information-template-05", edit, all_rules_config())
    assert v["Change Priority"] == "High"
    assert v["Change Impact"] is None


# ---------------------------------------------------------------- 比對工具

def test_text_diff_added_in_span():
    d = TextDiff("Name: ____  Date: ____", "Name: 王小明  Date: ____")
    assert d.added(6, 10).strip() == "王小明"
    assert d.added(18, 22) == ""


def test_align_with_inserted_paragraphs():
    tpl = ["一、說明：", "", "二、附件：", ""]
    fil = ["一、說明：", "第一行", "第二行", "二、附件：", "清單"]
    m = align(tpl, fil)
    assert m[0] == 0 and m[2] == 3


def test_detail_table_with_added_rows():
    """明細表多填了兩列（範本 6 列空白），後面「GRAND TOTAL」那一列往下移，仍要對得上。"""
    import copy

    def edit(d):
        t = d.tables[0]
        tr = t.rows[2]._tr
        for _ in range(2):
            tr.addnext(copy.deepcopy(tr))
        for i in range(8):
            cells = t.rows[2 + i].cells
            cells[1].paragraphs[0].text = f"品項{i + 1}"
            cells[2].paragraphs[0].text = str(i + 1)
        total = next(r for r in t.rows if "GRAND TOTAL" in r.cells[0].text)
        total.cells[2].paragraphs[0].text = "999"          # 偵測到的填寫位置：標籤右邊第一格
    v, _ = _values("requisition-form-05", edit)
    rows = v["明細表"]
    assert len(rows) == 8
    assert rows[0]["Details"] == "品項1" and rows[7]["Quantity"] == "8"
    assert v["GRAND TOTAL"] == "999"
