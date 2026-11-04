"""解析器單元測試（規格第 4 節、第 10 節）。"""
from __future__ import annotations

import datetime as dt
import time

import pytest

from aieip.core.detect import detect_fields
from aieip.core.ir import Paragraph, Table
from aieip.core.parsers import ParseError, parse, parse_bytes
from aieip.core.parsers import pdf_geometry as geo
from aieip.core.parsers import pdf_parser as pp
from aieip.core.parsers import pdf_symbols
from aieip.core.parsers.xlsx_parser import _excel_date_format, cell_value_text
from aieip.core.text_utils import clean_label, is_blank, normalize


def _cells(t: Table) -> dict[tuple[int, int], tuple[int, int, str]]:
    return {(c.row, c.col): (c.rowspan, c.colspan, c.text) for c in t.cells}


# ================================================================ 文字正規化

class TestTextUtils:
    def test_normalize_colons_and_strip(self):
        assert normalize("　姓名: ") == "姓名："

    @pytest.mark.parametrize("text", ["", "   ", "　　", "____", "＿＿", "．．．", "……", " _ ．"])
    def test_is_blank_true(self, text):
        assert is_blank(text)

    @pytest.mark.parametrize("text", ["姓名", "_a_", "1"])
    def test_is_blank_false(self, text):
        assert not is_blank(text)

    def test_clean_label(self):
        assert clean_label("姓　　名：") == "姓名"
        assert clean_label("申請人\n簽章:") == "申請人簽章"


# ================================================================ Word

class TestDocx:
    def test_merged_cells(self, fx):
        doc = parse(fx("docx_merge.docx"))
        t = doc.blocks[0]
        assert isinstance(t, Table) and (t.n_rows, t.n_cols) == (4, 4)
        cells = _cells(t)
        assert cells[(0, 0)] == (1, 4, "請假單")
        assert cells[(2, 0)] == (2, 1, "事由")       # 縱向合併
        assert cells[(2, 1)][:2] == (2, 3)           # 縱向＋橫向合併
        assert (0, 1) not in cells and (3, 0) not in cells
        assert t.cell_at(3, 3) is t.cell_at(2, 1)
        assert t.right_of(t.cell_at(1, 0)).col == 1

    def test_block_order(self, fx):
        doc = parse(fx("docx_order.docx"))
        kinds = [(b.kind, b.text if isinstance(b, Paragraph) else b.cells[0].text) for b in doc.blocks]
        assert kinds == [("paragraph", "請假單"), ("table", "姓名"),
                         ("paragraph", "注意事項：請於三日前提出"), ("table", "簽章")]
        assert [b.index for b in doc.blocks] == [0, 1, 2, 3]

    def test_underline_format_to_underscores(self, fx):
        doc = parse(fx("docx_underline.docx"))
        assert doc.blocks[0].text == "姓名：________  電話：____"

    def test_symbol_font_to_box(self, fx):
        doc = parse(fx("docx_symbol.docx"))
        assert doc.blocks[0].text == "性別：□男 □女"

    def test_nested_table(self, fx):
        doc = parse(fx("docx_nested.docx"))
        cell = doc.blocks[0].cell_at(0, 1)
        assert cell.nested and "內層A 內層B" in cell.text
        assert any("巢狀表格" in w for w in doc.warnings)


# ================================================================ Excel

class TestXlsx:
    def test_merged_cells(self, fx):
        doc = parse(fx("xlsx_merge.xlsx"))
        t = doc.blocks[0]
        assert t.sheet_name == "請假單"
        cells = _cells(t)
        assert cells[(0, 0)] == (1, 4, "請假單")
        assert cells[(2, 0)] == (2, 1, "事由")
        assert cells[(2, 1)] == (2, 3, "")

    def test_bordered_blank_kept_and_edges_trimmed(self, fx):
        doc = parse(fx("xlsx_border.xlsx"))
        t = doc.blocks[0]
        # B2:D3：D3 被框線包圍而保留；只有填色的 F8 被去除
        assert (t.n_rows, t.n_cols) == (2, 3)
        assert t.cell_at(0, 0).text == "姓名" and t.cell_at(1, 2).text == ""

    def test_hidden_sheet_skipped(self, fx):
        doc = parse(fx("xlsx_hidden.xlsx"))
        assert [b.sheet_name for b in doc.blocks] == ["表單"]

    def test_print_area(self, fx):
        doc = parse(fx("xlsx_print_area.xlsx"))
        t = doc.blocks[0]
        assert (t.n_rows, t.n_cols) == (3, 3)
        assert all("列印範圍外" not in c.text for c in t.cells)

    def test_values_dates_numbers_formulas(self, fx):
        doc = parse(fx("xlsx_values.xlsx"))
        t = doc.blocks[0]
        assert [t.cell_at(0, c).text for c in range(4)] == ["2024/03/05", "1234.5", "42", "=B1+C1"]
        assert any("公式沒有快取值" in w for w in doc.warnings)

    def test_symbol_font(self, fx):
        doc = parse(fx("xlsx_symbol.xlsx"))
        assert doc.blocks[0].cell_at(0, 1).text == "□男 □女"

    @pytest.mark.parametrize("fmt,value,expected", [
        ("yyyy/mm/dd", dt.date(2024, 3, 5), "2024/03/05"),
        ('yyyy"年"m"月"d"日"', dt.date(2024, 3, 5), "2024年3月5日"),
        ("yyyy-mm-dd hh:mm", dt.datetime(2024, 3, 5, 9, 7), "2024-03-05 09:07"),
        ("General", dt.date(2024, 3, 5), "2024/03/05"),
    ])
    def test_date_format(self, fmt, value, expected):
        assert cell_value_text(value, fmt) == expected

    def test_date_format_minutes_vs_month(self):
        assert _excel_date_format("hh:mm") == "%H:%M"
        assert _excel_date_format("mm/dd") == "%m/%d"


# ================================================================ PDF：幾何（以程式組合線條資料）

def _rect(x0, top, x1, bottom, stroke=False, fill=True):
    return {"x0": x0, "top": top, "x1": x1, "bottom": bottom, "stroke": stroke, "fill": fill}


def _line(x0, top, x1, bottom):
    return {"x0": x0, "top": top, "x1": x1, "bottom": bottom}


def _char(text, x0, top, size=12.0, font="ABCDEF+MingLiU", upright=True):
    return {"text": text, "x0": x0, "x1": x0 + size, "top": top, "bottom": top + size,
            "fontname": font, "upright": upright, "size": size}


def _chars(s, x0, top, size=12.0, **kw):
    return [_char(ch, x0 + i * size, top, size, **kw) for i, ch in enumerate(s)]


def _grid_rects(xs, ys, skip_v=(), skip_h=(), w=0.5):
    """Word 匯出風格：每格一段細長填滿矩形。"""
    out = []
    for k, y in enumerate(ys):
        for j in range(len(xs) - 1):
            if (k, j) not in skip_h:
                out.append(_rect(xs[j], y - w / 2, xs[j + 1], y + w / 2))
    for k, x in enumerate(xs):
        for i in range(len(ys) - 1):
            if (k, i) not in skip_v:
                out.append(_rect(x - w / 2, ys[i], x + w / 2, ys[i + 1]))
    return out


class TestPdfGeometry:
    def test_thin_filled_rect_becomes_line(self):
        g = geo.collect_segments([], [_rect(10, 100, 200, 100.5), _rect(50, 10, 50.6, 90)])
        assert len(g.h) == 1 and len(g.v) == 1
        assert g.h[0].pos == pytest.approx(100.25) and (g.h[0].start, g.h[0].end) == (10, 200)
        assert g.v[0].pos == pytest.approx(50.3)

    def test_filled_background_rect_ignored(self):
        g = geo.collect_segments([], [_rect(10, 10, 200, 100, stroke=False, fill=True)])
        assert g.h == [] and g.v == []

    def test_stroked_rect_gives_four_edges(self):
        g = geo.collect_segments([], [_rect(10, 10, 200, 100, stroke=True, fill=False)])
        assert len(g.h) == 2 and len(g.v) == 2

    def test_diagonal_line_ignored(self):
        g = geo.collect_segments([{"x0": 0, "top": 0, "x1": 100, "bottom": 100,
                                   "pts": [(0, 0), (100, 100)]}], [])
        assert g.h == [] and g.v == []

    def test_checkbox_square(self):
        g = geo.collect_segments([], [_rect(10, 10, 20, 20, stroke=True, fill=False)])
        assert g.checkboxes == [(10, 10, 20, 20)] and g.h == [] and g.v == []

    def test_merge_collinear_segments(self):
        segs = [geo.Segment("h", 100.0, 0, 50), geo.Segment("h", 100.4, 51, 120),
                geo.Segment("h", 100.2, 121.5, 200), geo.Segment("h", 100.0, 260, 300),
                geo.Segment("h", 130.0, 0, 50)]
        merged = geo.merge_segments(segs)
        spans = sorted((round(s.pos), s.start, s.end) for s in merged)
        assert spans == [(100, 0, 200), (100, 260, 300), (130, 0, 50)]

    def test_grid_with_merged_cells(self):
        xs, ys = [72, 172, 272, 372], [100, 130, 160, 190]
        # 第 0 列整列合併；(2,1)～(2,2) 合併；(1,0)～(2,0) 縱向合併
        rects = _grid_rects(xs, ys, skip_v={(1, 0), (2, 0), (2, 2)}, skip_h={(2, 0)})
        tables, free_h, _ = geo.find_tables(geo.collect_segments([], rects))
        assert len(tables) == 1 and free_h == []
        t = tables[0]
        assert (t.n_rows, t.n_cols) == (3, 3)
        spans = {(c.row, c.col): (c.rowspan, c.colspan) for c in t.cells}
        assert spans == {(0, 0): (1, 3), (1, 0): (2, 1), (1, 1): (1, 1), (1, 2): (1, 1), (2, 1): (1, 2)}
        assert t.bbox == pytest.approx((72, 100, 372, 190), abs=0.6)

    def test_region_outside_lines_excluded(self):
        # L 形：右下角沒有框線的區域不屬於表格
        h = [geo.Segment("h", 0, 0, 200), geo.Segment("h", 50, 0, 200), geo.Segment("h", 100, 0, 100)]
        v = [geo.Segment("v", 0, 0, 100), geo.Segment("v", 100, 0, 100), geo.Segment("v", 200, 0, 50)]
        t = geo.build_grid_table(h, v)
        assert {(c.row, c.col) for c in t.cells} == {(0, 0), (0, 1), (1, 0)}

    def test_single_box_is_1x1_table(self):
        tables, _, _ = geo.find_tables(geo.collect_segments([], [_rect(50, 50, 300, 120, stroke=True, fill=False)]))
        assert len(tables) == 1 and (tables[0].n_rows, tables[0].n_cols) == (1, 1)

    def test_lone_line_is_not_table(self):
        tables, free_h, _ = geo.find_tables(geo.collect_segments([_line(100, 200, 250, 200)], []))
        assert tables == [] and len(free_h) == 1


class TestPdfAssembly:
    def _page(self, chars=(), lines=(), rects=(), **kw):
        return pp.PageData(width=595, height=842, chars=list(chars), lines=list(lines), rects=list(rects), **kw)

    def test_text_assigned_to_cells(self):
        xs, ys = [72, 172, 272], [100, 130, 160]
        chars = _chars("姓名", 80, 108) + _chars("部門", 80, 138) + _chars("說明文字", 72, 200)
        doc = pp.build_document([self._page(chars, rects=_grid_rects(xs, ys))])
        t, p = doc.blocks
        assert isinstance(t, Table) and t.cell_at(0, 0).text == "姓名" and t.cell_at(1, 0).text == "部門"
        assert t.cell_at(0, 1).text == "" and t.cell_at(0, 1).bbox == pytest.approx((172, 100, 272, 130), abs=0.6)
        assert isinstance(p, Paragraph) and p.text == "說明文字" and p.page == 0

    def test_lines_sorted_by_coordinates_not_stream_order(self):
        chars = list(reversed(_chars("申請日期", 72, 100)))
        doc = pp.build_document([self._page(chars)])
        assert doc.blocks[0].text == "申請日期"

    def test_gap_becomes_spaces(self):
        chars = _chars("姓名：", 72, 100) + _chars("電話：", 250, 100)
        doc = pp.build_document([self._page(chars)])
        text = doc.blocks[0].text
        assert text.startswith("姓名：") and text.endswith("電話：") and "   " in text
        assert len(doc.blocks[0].char_x) == len(text)

    def test_drawn_underline_becomes_blank_span(self):
        chars = _chars("姓名：", 72, 100)
        doc = pp.build_document([self._page(chars, rects=[_rect(110, 112, 220, 112.6)])])
        p = doc.blocks[0]
        assert len(p.blank_spans) == 1
        assert p.blank_spans[0].char_offset == len(p.text)
        assert p.blank_spans[0].bbox[0] == 110 and p.blank_spans[0].bbox[2] == 220

    def test_text_underline_is_not_blank_span(self):
        chars = _chars("重要標題", 72, 100)
        doc = pp.build_document([self._page(chars, rects=[_rect(72, 112, 120, 112.6)])])
        assert doc.blocks[0].blank_spans == []

    def test_short_line_ignored(self):
        chars = _chars("姓名：", 72, 100)
        doc = pp.build_document([self._page(chars, rects=[_rect(110, 112, 130, 112.6)])])
        assert doc.blocks[0].blank_spans == []

    def test_excel_lone_bottom_border(self):
        chars = _chars("申請人", 72, 100)
        doc = pp.build_document([self._page(chars, lines=[_line(150, 116, 300, 116)])])
        p = doc.blocks[0]
        assert [s.char_offset for s in p.blank_spans] == [3]

    def test_symbol_font_chars_mapped(self):
        chars = _chars("同意", 72, 100) + [_char("", 100, 100, font="ABCDEF+Wingdings-Regular"),
                                         _char("是", 112, 100)]
        doc = pp.build_document([self._page(chars)])
        assert "□" in doc.blocks[0].text and "" not in doc.blocks[0].text

    def test_drawn_checkbox_inserted(self):
        chars = _chars("婚姻：", 72, 100) + _chars("已婚", 124, 100)
        doc = pp.build_document([self._page(chars, rects=[_rect(110, 101, 120, 111, stroke=True, fill=False)])])
        assert doc.blocks[0].text.replace(" ", "") == "婚姻：□已婚"

    def test_rotated_text_ignored(self):
        chars = _chars("姓名", 72, 100) + [_char("浮", 300, 300, upright=False)]
        doc = pp.build_document([self._page(chars)])
        assert [b.text for b in doc.blocks] == ["姓名"]

    def test_repeated_header_and_header_footer(self):
        xs, ys = [72, 172, 272], [100, 130, 160, 190]
        pages = []
        for n in range(3):
            chars = (_chars("公司內部表單", 72, 20) + _chars(f"第{n + 1}頁", 500, 810, size=9)
                     + _chars("日期", 80, 108) + _chars("金額", 180, 108))
            pages.append(self._page(chars, rects=_grid_rects(xs, ys)))
        doc = pp.build_document(pages)
        assert all(isinstance(b, Table) for b in doc.blocks)          # 頁首頁尾已移除
        assert [b.repeated_header for b in doc.blocks] == [False, True, True]
        assert [b.page for b in doc.blocks] == [0, 1, 2]

    def test_precheck_scanned(self):
        with pytest.raises(ParseError, match="掃描檔"):
            pp.precheck([self._page(_chars("ab", 0, 0), has_images=True)])

    def test_precheck_garbled(self):
        bad = [_char("(cid:123)", i * 10, 0) for i in range(10)] + _chars("正常文字", 0, 50)
        with pytest.raises(ParseError, match="無法正確讀出"):
            pp.precheck([self._page(bad)])
        pua = [_char("", i * 10, 0) for i in range(5)] + _chars("正常文字正常文字", 0, 50)
        with pytest.raises(ParseError):
            pp.precheck([self._page(pua)])

    def test_precheck_symbol_font_not_garbled(self):
        boxes = [_char("", i * 10, 0, font="Wingdings") for i in range(10)] + _chars("正常文字", 0, 50)
        pp.precheck([self._page(boxes)])       # 不丟例外

    def test_borderless_warning_for_excel(self):
        chars = []
        for i in range(6):
            chars += _chars(f"項目{i}", 72, 100 + i * 40)
        doc = pp.build_document([self._page(chars)], creator="Microsoft® Excel® 2019")
        assert any("沒有框線" in w for w in doc.warnings)


class TestPdfSymbols:
    @pytest.mark.parametrize("font,ch,expected", [
        ("Wingdings", "", "□"), ("ABCDEF+Wingdings-Regular", "", "□"),
        ("Wingdings", "", "☑"), ("Wingdings 2", "", "□"), ("Wingdings2", "", "☑"),
        ("Wingdings", "", "○"), ("Wingdings", "¨", "□"),
    ])
    def test_map(self, font, ch, expected):
        assert pdf_symbols.convert_char(ch, font) == expected

    def test_regular_font_pua_not_converted(self):
        assert pdf_symbols.convert_char("", "MingLiU") is None

    def test_word_sym(self):
        assert pdf_symbols.convert_sym("Wingdings", "F0A8") == "□"
        assert pdf_symbols.convert_sym("Wingdings", "00A8") == "□"


# ================================================================ PDF：實際檔案（reportlab 產生）

class TestPdfFiles:
    def test_table_with_merged_cells(self, fx):
        doc = parse(fx("pdf_table.pdf"))
        t = doc.blocks[0]
        assert isinstance(t, Table) and (t.n_rows, t.n_cols) == (3, 4) and t.page == 0
        cells = _cells(t)
        assert cells[(0, 0)] == (1, 4, "請假單")
        assert cells[(1, 0)] == (1, 1, "姓名") and cells[(1, 2)] == (1, 1, "部門")
        assert cells[(2, 1)] == (1, 3, "")

    def test_drawn_underlines(self, fx):
        doc = parse(fx("pdf_underline.pdf"))
        p0, p1 = doc.blocks
        assert p0.text.startswith("姓名：") and p0.text.endswith("電話：")
        assert len(p0.blank_spans) == 2
        assert p1.text == "加底線的標題" and p1.blank_spans == []

    def test_excel_bottom_border(self, fx):
        doc = parse(fx("pdf_excel_bottom.pdf"))
        assert doc.blocks[0].text == "申請人" and len(doc.blocks[0].blank_spans) == 1

    def test_checkbox_chars_and_drawn(self, fx):
        doc = parse(fx("pdf_checkbox.pdf"))
        assert doc.blocks[0].text == "性別：□男 □女"
        assert doc.blocks[1].text.replace(" ", "") == "婚姻：□已婚□未婚"

    def test_wingdings(self, fx):
        doc = parse(fx("pdf_wingdings.pdf"))
        assert doc.blocks[0].text.count("□") == 2

    def test_scanned_rejected(self, fx):
        with pytest.raises(ParseError, match="掃描檔"):
            parse(fx("pdf_scanned.pdf"))

    def test_repeated_header_and_page_header_removed(self, fx):
        doc = parse(fx("pdf_repeat_header.pdf"))
        assert [type(b).__name__ for b in doc.blocks] == ["Table", "Table"]
        assert [b.repeated_header for b in doc.blocks] == [False, True]

    def test_rotated_page(self, fx):
        doc = parse(fx("pdf_rotated.pdf"))
        assert doc.blocks[0].text == "姓名：" and len(doc.blocks[0].blank_spans) == 1
        assert any("旋轉" in w for w in doc.warnings)

    def test_acroform_warning(self, tmp_path):
        from reportlab.pdfgen import canvas
        path = tmp_path / "form.pdf"
        c = canvas.Canvas(str(path))
        c.drawString(72, 750, "Name:")
        c.acroForm.textfield(name="name", x=120, y=740, width=200, height=20)
        c.save()
        doc = parse(path)
        assert any("正式表單欄位" in w for w in doc.warnings)

    def test_parse_bytes(self, fx):
        data = fx("pdf_table.pdf").read_bytes()
        assert parse_bytes(data, "x.pdf").blocks[0].n_cols == 4

    def test_unsupported_format(self, tmp_path):
        p = tmp_path / "a.txt"
        p.write_text("x")
        with pytest.raises(ParseError, match="不支援"):
            parse(p)


# ================================================================ 效能（規格 1.3）

@pytest.mark.parametrize("name,limit", [("docx_leave.docx", 3.0), ("xlsx_leave.xlsx", 3.0), ("pdf_leave.pdf", 5.0)])
def test_parse_and_detect_speed(fx, name, limit):
    path = fx(name)
    t0 = time.perf_counter()
    detect_fields(parse(path))
    assert time.perf_counter() - t0 < limit
