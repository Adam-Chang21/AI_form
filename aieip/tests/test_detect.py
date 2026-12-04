"""欄位偵測單元測試（規格第 5 節）：每條規則、型別推斷、合併與去重各有獨立測試。"""
from __future__ import annotations

import pytest

from aieip.core.detect import detect_rules, infer_anchor, merge_and_dedupe
from aieip.core.detect.classify import classify_table, classify_text
from aieip.core.detect.inline_rules import scan_inline
from aieip.core.detect.type_infer import infer_type
import re

from aieip.core.ir import BlankSpan, Cell, Paragraph, Table
from aieip.core.models import FieldCandidate, Location
from aieip.tests.conftest import make_doc, make_table


def labels(cands):
    return [(c.detected_by, c.label) for c in cands]


def at(c: FieldCandidate):
    """位置所在的儲存格（列, 欄），0 起算；取路徑中最內層的 R、C。"""
    m = re.findall(r"R(\d+)/C(\d+)", c.location.node or "")
    return (int(m[-1][0]) - 1, int(m[-1][1]) - 1) if m else None


# ================================================================ ① 儲存格分類

class TestClassify:
    @pytest.mark.parametrize("text,cls", [
        ("", "blank"), ("  ＿＿ ", "blank"),
        ("姓名", "label"), ("申請人：", "label"),
        ("□男 □女", "inline"), ("姓名：____", "inline"), ("  年  月  日", "inline"),
        ("123", "static"),
        ("本表填寫完畢後請送交人事單位辦理後續作業", "title"),
        ("出生年月日", "label"),          # 年月日之間沒有填寫空間 → 是標籤，不是日期填寫區
    ])
    def test_classify_text(self, text, cls):
        assert classify_text(text) == cls

    def test_full_width_merged_is_title(self):
        t = make_table([["請假單", None, None], ["姓名", "", ""]], merges=[(0, 0, 1, 3)])
        assert classify_table(t)[(0, 0)] == "title"


# ================================================================ ② 表格型規則

class TestTableRules:
    def test_t1_label_right_blank(self):
        doc = make_doc(make_table([["姓名", "", "部門", ""]]))
        cands = detect_rules(doc)
        assert labels(cands) == [("T1", "姓名"), ("T1", "部門")]
        assert [at(c) for c in cands] == [(0, 1), (0, 3)]
        assert cands[0].anchor.direction == "right" and cands[0].anchor.label_text == "姓名"

    def test_t1_skips_merged_extension(self):
        t = make_table([["姓名", None, ""], ["x", "y", "z"]], merges=[(0, 0, 1, 2)])
        cands = detect_rules(make_doc(t))
        assert labels(cands) == [("T1", "姓名")] and at(cands[0]) == (0, 2)

    def test_t2_label_below_blank(self):
        doc = make_doc(make_table([["事由", "附件"], ["", "說明"]]))
        cands = detect_rules(doc)
        assert labels(cands) == [("T2", "事由")]
        assert at(cands[0]) == (1, 0) and cands[0].anchor.direction == "below"

    def test_t2_not_when_right_is_inline(self):
        doc = make_doc(make_table([["假別", "□事假 □病假"], ["", ""]]))
        cands = detect_rules(doc)
        assert ("T2", "假別") not in labels(cands)
        assert labels(cands) == [("I2", "假別")]

    def test_t3_detail_table(self):
        rows = [["費用明細", None, None, None],
                ["項次", "日期", "項目", "金額"],
                ["1", "", "", ""],
                ["2", "", "", ""],
                ["3", "", "", ""],
                ["合計", None, None, ""]]
        t = make_table(rows, merges=[(0, 0, 1, 4), (5, 0, 1, 3)])
        cands = detect_rules(make_doc(t))
        assert labels(cands) == [("T3", "費用明細"), ("T1", "合計")]
        d = cands[0]
        assert d.type == "detail_table" and d.blank_rows == 3
        assert [(c.label, c.type) for c in d.children] == [("日期", "date"), ("項目", "text"), ("金額", "number")]
        assert at(d) == (2, 1) and [at(c) for c in d.children] == [(2, 1), (2, 2), (2, 3)]

    def test_t3_needs_two_blank_rows(self):
        cands = detect_rules(make_doc(make_table([["日期", "項目"], ["", ""]])))
        assert [c.detected_by for c in cands] == ["T2", "T2"]

    def test_t3_can_be_disabled(self):
        rows = [["日期", "項目"], ["", ""], ["", ""]]
        cands = detect_rules(make_doc(make_table(rows)), {"detect": {"enable_detail_table": False}})
        assert all(c.detected_by != "T3" for c in cands)

    def test_t3_header_row_not_used_by_t2(self):
        rows = [["日期", "項目", "金額"], ["", "", ""], ["", "", ""]]
        cands = detect_rules(make_doc(make_table(rows)))
        assert labels(cands) == [("T3", "明細表")]

    def test_t4_label_and_blank_in_same_cell(self):
        doc = make_doc(make_table([["申請人：", "部門：  "], ["備註", "說明"]]))
        cands = detect_rules(doc)
        assert labels(cands) == [("T4", "申請人"), ("T4", "部門")]
        assert at(cands[0]) == (0, 0) and cands[0].anchor.direction == "same_cell"

    def test_rule_order_t1_before_t4(self):
        # 「申請人：」右側為空白 → T1 取右側；不再以 T4 重複產生
        cands = detect_rules(make_doc(make_table([["申請人：", ""]])))
        assert labels(cands) == [("T1", "申請人")]

    def test_repeated_header_not_detected(self):
        t = make_table([["日期", "項目"], ["", ""], ["", ""]], page=1, repeated_header=True)
        assert detect_rules(make_doc(t, fmt="pdf")) == []

    def test_nested_table_detected(self):
        """巢狀表格是儲存格的子節點，也會偵測；位置是巢狀表格內的路徑。"""
        inner = make_table([["電話", ""]])
        outer = Table(n_rows=1, n_cols=2, cells=[Cell(row=0, col=0, text="聯絡方式"),
                                                 Cell(row=0, col=1, children=[Paragraph(text=""), inner])])
        doc = make_doc(outer)
        cands = detect_rules(doc)
        assert labels(cands) == [("T1", "電話")]
        assert cands[0].location.node == "T1/R1/C2/T1/R1/C2"
        assert doc.where(cands[0].location.node).table is inner


# ================================================================ ③ 行內樣式規則

class TestInlineRules:
    def test_i1_underscores(self):
        hits = scan_inline("姓名：________  電話：____")
        assert [(h.rule, h.label, h.span) for h in hits] == [("I1", "姓名", (3, 11)), ("I1", "電話", (16, 20))]

    def test_i1_full_width_and_spaces(self):
        hits = scan_inline("地址：　　　　 職稱:     ")
        assert [(h.rule, h.label) for h in hits] == [("I1", "地址"), ("I1", "職稱")]

    def test_i1_label_stops_at_punctuation(self):
        hits = scan_inline("請填寫下列資料，姓名：____")
        assert hits[0].label == "姓名"

    def test_i2_choice(self):
        hits = scan_inline("性別：□男 ☐女 ○其他")
        assert [(h.rule, h.label, h.options) for h in hits] == [("I2", "性別", ["男", "女", "其他"])]

    def test_i2_two_groups(self):
        hits = scan_inline("性別：□男 □女  婚姻：□已婚 □未婚")
        assert [(h.label, h.options) for h in hits] == [("性別", ["男", "女"]), ("婚姻", ["已婚", "未婚"])]

    def test_i2_label_from_left_cell(self):
        cands = detect_rules(make_doc(make_table([["假別", "□事假 □病假 □公假"]])))
        assert [(c.detected_by, c.label, c.type, c.options) for c in cands] == [
            ("I2", "假別", "choice", ["事假", "病假", "公假"])]
        assert cands[0].anchor.direction == "right"

    def test_i3_single_checkbox(self):
        hits = scan_inline("□ 本人已詳閱說明")
        assert [(h.rule, h.label, h.type) for h in hits] == [("I3", "本人已詳閱說明", "checkbox")]

    def test_i4_date(self):
        cands = detect_rules(make_doc("申請日期：   年   月   日"))
        assert [(c.detected_by, c.label, c.type) for c in cands] == [("I4", "申請日期", "date")]

    def test_i4_era_prefix_skipped(self):
        hits = scan_inline("填表日期：中華民國   年   月   日")
        assert hits[0].label == "填表日期"

    def test_i4_slash_date(self):
        cands = detect_rules(make_doc("生效日：    /    /    "))
        assert labels(cands) == [("I4", "生效日")]

    def test_i4_range(self):
        cands = detect_rules(make_doc(make_table([["請假期間", "  年  月  日 至   年  月  日"]])))
        assert labels(cands) == [("I4", "起"), ("I4", "迄")]
        assert all([p.label for p in c.parents] == ["請假期間"] for c in cands)

    def test_i5_other_explain(self):
        hits = scan_inline("假別：□事假 □病假 □其他____")
        assert [(h.rule, h.label) for h in hits] == [("I2", "假別"), ("I5", "其他")]
        assert hits[0].options == ["事假", "病假", "其他"]

    def test_i5_other_with_brackets(self):
        hits = scan_inline("用途：□自用 □其他（　　　）")
        assert [h.rule for h in hits] == ["I2", "I5"]

    def test_paragraph_outside_table(self):
        doc = make_doc("申請人：________", "□ 本人同意")
        cands = detect_rules(doc)
        assert labels(cands) == [("I1", "申請人"), ("I3", "本人同意")]
        assert cands[0].location.node == "P1" and cands[0].location.span == (4, 12)

    def test_pdf_blank_span_as_underline(self):
        p = Paragraph(index=0, text="姓名：   電話：", page=0, bbox=(72, 100, 300, 112),
                      blank_spans=[BlankSpan(char_offset=3, bbox=(110, 100, 200, 112)),
                                   BlankSpan(char_offset=9, bbox=(240, 100, 300, 112))],
                      char_x=[(72 + i * 12, 84 + i * 12) for i in range(9)])
        cands = detect_rules(make_doc(p, fmt="pdf", page_sizes=[(595, 842)]))
        assert labels(cands) == [("I1", "姓名"), ("I1", "電話")]
        assert cands[0].location.span == (3, 3) and cands[0].location.bbox == (110, 100, 200, 112)
        assert cands[1].location.bbox == (240, 100, 300, 112) and cands[1].location.page == 0

    def test_pdf_blank_span_label_without_colon(self):
        p = Paragraph(index=0, text="申請人", page=0, bbox=(72, 100, 108, 112),
                      blank_spans=[BlankSpan(char_offset=3, bbox=(150, 100, 300, 116))],
                      char_x=[(72 + i * 12, 84 + i * 12) for i in range(3)])
        cands = detect_rules(make_doc(p, fmt="pdf", page_sizes=[(595, 842)]))
        assert labels(cands) == [("I1", "申請人")]


# ================================================================ ④ 型別推斷

class TestTypeInfer:
    @pytest.mark.parametrize("label,typ,hint,unc", [
        ("請假日期", "date", None, False), ("起日", "date", None, False), ("出差期間", "date", None, False),
        ("金額", "number", None, False), ("請假天數", "number", None, False), ("合計", "number", None, False),
        ("申請人簽章", "text", None, False), ("主管", "text", None, False),     # 簽核欄是文字（沒有簽名型別）
        ("核准", "text", None, False), ("主管意見", "text", None, False),
        ("聯絡電話", "text", "phone", False), ("手機", "text", "phone", False),
        ("Email", "text", "email", False), ("電子信箱", "text", "email", False),
        ("身分證字號", "text", "tw_id", False),
        ("姓名", "text", None, False),
        ("車牌", "text", None, True),
    ])
    def test_infer(self, label, typ, hint, unc):
        g = infer_type(label)
        assert (g.type, g.format_hint, g.uncertain) == (typ, hint, unc)

    def test_uncertain_flag_and_note(self):
        cands = detect_rules(make_doc(make_table([["車牌", ""]])))
        assert cands[0].type == "text" and cands[0].type_uncertain and "型別不確定" in cands[0].note

    def test_fixed_types_not_inferred(self):
        cands = detect_rules(make_doc(make_table([["金額", "□現金 □匯款"]])))
        assert cands[0].type == "choice"


# ================================================================ ⑤ 合併與去重

def _cand(rule, span, label="x", block=0):
    return FieldCandidate(label=label, location=Location(node=f"P{block + 1}", span=span), detected_by=rule)


class TestMergeDedupe:
    def test_priority_on_same_position(self):
        out = merge_and_dedupe([_cand("I1", (3, 8), "a"), _cand("I4", (2, 10), "b")])
        assert labels(out) == [("I4", "b")]

    def test_full_priority_order(self):
        order = ["T3", "I2", "I4", "T1", "T4", "I1", "T2", "I3"]
        for i, hi in enumerate(order):
            for lo in order[i + 1:]:
                out = merge_and_dedupe([_cand(lo, (0, 5)), _cand(hi, (0, 5))])
                assert [c.detected_by for c in out] == [hi], (hi, lo)

    def test_non_overlapping_kept(self):
        out = merge_and_dedupe([_cand("I1", (0, 3), "a"), _cand("I1", (5, 8), "b")])
        assert len(out) == 2

    def test_i5_kept_with_i2(self):
        out = merge_and_dedupe([_cand("I2", (0, 20)), _cand("I5", (15, 20), "y")])
        assert [c.detected_by for c in out] == ["I2", "I5"]

    def test_duplicate_labels_kept(self):
        """同名欄位不改標籤（不加「（2）」），由欄位樹上的位置區分。"""
        doc = make_doc(make_table([["日期", "", "日期", ""], ["日期", "", "x", "y"]]))
        cands = detect_rules(doc)
        assert [c.label for c in cands] == ["日期", "日期", "日期"]
        assert [at(c) for c in cands] == [(0, 1), (0, 3), (1, 1)]

    def test_date_beats_underline_in_same_text(self):
        doc = make_doc("日期：____年__月__日")
        assert labels(detect_rules(doc)) == [("I4", "日期")]


# ================================================================ 整合與其他

class TestInferAnchor:
    def test_table_left_label(self):
        doc = make_doc(make_table([["姓名", ""]]))
        a = infer_anchor(doc, Location(node="T1/R1/C2"))
        assert (a.label_text, a.direction) == ("姓名", "right")

    def test_table_above_label(self):
        doc = make_doc(make_table([["事由"], [""]]))
        a = infer_anchor(doc, Location(node="T1/R2/C1"))
        assert (a.label_text, a.direction) == ("事由", "below")

    def test_paragraph(self):
        doc = make_doc("聯絡地址：")
        a = infer_anchor(doc, Location(node="P1"))
        assert a.label_text == "聯絡地址"

    def test_pdf_region(self):
        p = Paragraph(index=0, text="身分證字號", page=0, bbox=(72, 100, 132, 112))
        doc = make_doc(p, fmt="pdf", page_sizes=[(595, 842)])
        a = infer_anchor(doc, Location(page=0, bbox=(140, 98, 300, 114)))
        assert (a.label_text, a.direction) == ("身分證字號", "right")
