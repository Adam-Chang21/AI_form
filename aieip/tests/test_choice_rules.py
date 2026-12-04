"""勾選選項（choice_rules）：先取整格／整段文字，再切成題目與選項。"""
from __future__ import annotations

from aieip.core.detect import detect_rules
from aieip.core.detect.choice_rules import build_units, parse_group
from aieip.core.ir import Paragraph
from aieip.tests.conftest import make_doc, make_table


def path(c):
    return "／".join([*(p.label for p in c.parents), c.label])


def fields(doc):
    return {path(c): c for c in detect_rules(doc)}


ECN_CELL = "\n".join([
    "(D)問題D□(       )提案單 □(         )內矯單",
    " □製程聯絡單  □其他：(      )",
    "(E)問題E?□驗證 □自驗 □免驗證",
    "(H)問題H？□立即影響",
    " □中等影響  □較無影響  (若是則業務、CE特別注意)",
    "(I)問題I：□已告知□另發通報",
    "告知 □採實際現場教導方式。 (可複選)",
])


def test_question_continues_on_lines_starting_with_box():
    f = fields(make_doc(make_table([[ECN_CELL]])))
    assert f["問題D"].options == ["提案單", "內矯單", "製程聯絡單", "其他"]
    assert f["問題E"].options == ["驗證", "自驗", "免驗證"]
    assert f["問題H"].options == ["立即影響", "中等影響", "較無影響"]      # 括號說明不是選項的一部分


def test_option_fills_are_children_of_question():
    f = fields(make_doc(make_table([[ECN_CELL]])))
    assert {"問題D／提案單", "問題D／內矯單", "問題D／其他"} <= set(f)
    assert all(f[k].type == "text" for k in ("問題D／提案單", "問題D／其他"))


def test_wrapped_option_joined_and_multiple_anywhere():
    # 「□另發通報 / 告知」換行：接回同一個選項；「(可複選)」在最後一行也算
    f = fields(make_doc(make_table([[ECN_CELL]])))
    assert f["問題I"].options == ["已告知", "另發通報告知", "採實際現場教導方式"]
    assert f["問題I"].multiple is True


def test_different_mark_is_sub_option():
    cell = "通報者類別：□醫療相關機構︰○醫院 ○診所 ○其他︰____\n□廠商 □民眾"
    f = fields(make_doc(make_table([["通報者", cell]])))
    assert f["通報者類別"].options == ["醫療相關機構", "廠商", "民眾"]
    assert f["通報者類別／醫療相關機構"].options == ["醫院", "診所", "其他"]
    assert "通報者類別／醫療相關機構／其他" in f


def test_sub_question_label_before_colon():
    cell = "來源：□由醫療人員轉知︰職稱︰○醫師 ○藥師\n□自行通報"
    f = fields(make_doc(make_table([["通報", cell]])))
    assert f["來源"].options == ["由醫療人員轉知", "自行通報"]
    assert f["來源／職稱"].options == ["醫師", "藥師"]


def test_same_mark_after_option_colon_is_sub_option():
    paras = ["□\tpersonal use：(1)copy of ID card",
             "□\tInspection and registration：□\tMedicine and medical instruments：(1)copy",
             "□\tCosmetics：(1)copy of registration"]
    u = build_units(paras)[0]
    opts = parse_group(u.text, 0, len(u.text), "□", u.at_line_head)
    assert [o.name for o in opts] == ["personal use", "Inspection and registration", "Cosmetics"]
    assert opts[1].sub_label is None and [o.name for o in opts[1].sub] == ["Medicine and medical instruments"]


def test_fields_inside_option_go_under_question_and_option():
    cell = "申請者：□個人 □廠商︰公司名稱︰________電話︰________"
    f = fields(make_doc(make_table([["申請", cell]])))
    assert f["申請者"].options == ["個人", "廠商"]
    assert {"申請者／廠商／公司名稱", "申請者／廠商／電話"} <= set(f)


def test_standalone_boxes_without_question_are_checkboxes():
    f = fields(make_doc(make_table([["□ 本人同意上述條款\n□ 已閱讀注意事項"]])))
    assert f["本人同意上述條款"].type == "checkbox" and f["已閱讀注意事項"].type == "checkbox"


def test_paragraph_outside_table_uses_same_parsing():
    doc = make_doc(Paragraph(text="承辦人是否已聯繫原切結地衛生局：□否 □是_______________衛生局"))
    f = fields(doc)
    q = f["承辦人是否已聯繫原切結地衛生局"]
    assert q.type == "choice" and q.options == ["否", "是"]


def test_left_label_is_parent_of_several_questions():
    f = fields(make_doc(make_table([["變更內容", ECN_CELL]])))
    assert {"變更內容／問題D", "變更內容／問題E", "變更內容／問題I"} <= set(f)
