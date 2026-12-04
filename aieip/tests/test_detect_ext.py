"""通用規則擴充的單元測試：
標籤整理、多行選項延續、選項附帶填寫區、複選字樣、I6 提示句、T5 二維表格、
欄標題優先、重複標籤加上層標題、區塊切分、低信心欄位，以及標準答案回歸測試。"""
from __future__ import annotations

import re

import pytest

from aieip.core.detect import detect_rules
from aieip.core.detect.classify import classify_text
from aieip.core.detect.inline_rules import cell_segments, scan_inline, scan_prompt
from aieip.core.detect.regions import region_text, split_document
from aieip.core.ir import Paragraph
from aieip.core.parsers import parse
from aieip.core.schema import build_schema, enabled_only, walk
from aieip.core.text_utils import clean_label
from aieip.tests.conftest import all_rules_config, make_doc, make_table
from aieip.tools.evaluate import GOLDEN_DIR, evaluate_rules, find_goldens, label_sim, match, Item


def rc(c):
    """位置所在的儲存格（列, 欄），0 起算。"""
    m = re.findall(r"R(\d+)/C(\d+)", c.location.node or "")
    return (int(m[-1][0]) - 1, int(m[-1][1]) - 1) if m else None


def para(c):
    """格內第幾段（0 起算）；整格或表格外段落為 None。"""
    m = re.search(r"/C\d+/P(\d+)$", c.location.node or "")
    return int(m[1]) - 1 if m else None


def path(c):
    """上層標籤與欄位標籤（欄位樹上的路徑）。"""
    return "／".join([*(p.label for p in c.parents), c.label])


def by_pos(cands):
    return {(*rc(c), para(c)): c for c in cands}


# ================================================================ 標籤整理

class TestCleanLabel:
    @pytest.mark.parametrize("raw,label", [
        ("(A)\n受\n文\n者", "受文者"),              # 項目編號＋直排
        ("( L)圖面發放紀錄(知管)", "圖面發放紀錄(知管)"),
        ("一、變更項目：", "變更項目"),
        ("(E)問題E?", "問題E"),
        ("1. 申請人", "申請人"),
        ("BOM(助理)", "BOM(助理)"),                 # 成對括號保留
        ("事由)", "事由"),                          # 不成對括號去除
        ("(簽章)", "簽章"),                         # 整段被括號包住
        ("1.5倍", "1.5倍"),                         # 小數不是編號
        ("A級", "A級"),
        ("一、", "一、"),                           # 整段就是編號 → 保留
    ])
    def test_clean_label(self, raw, label):
        assert clean_label(raw) == label


# ================================================================ 儲存格分類

class TestClassifyExt:
    @pytest.mark.parametrize("text,cls", [
        ("軟體變更：    零件變更：    機械變更：    PCB/CASE變更：", "inline"),   # 長文字中的標籤＋空白
        ("姓名：   電話：   ", "inline"),
        ("申請人：", "label"),                      # 單一「標籤：」仍是標籤（交給 T1／T4）
        ("相關單位(會簽)", "label"),
    ])
    def test_classify(self, text, cls):
        assert classify_text(text) == cls


# ================================================================ 行內規則擴充

class TestInlineExt:
    def test_other_with_colon_and_brackets(self):
        hits = scan_inline("□製程聯絡單  □其他：(      )")
        assert [h.rule for h in hits] == ["I2", "I5"] and hits[1].label == "其他"

    @pytest.mark.parametrize("text,multi", [
        ("問題I：□已告知□另發通報 (可複選)", True),
        ("用途：□甲 □乙（多選）", True),
        ("問題：□是□否（不可複選）", False),
        ("問題：□是□否", False),
    ])
    def test_multiple_keyword(self, text, multi):
        assert scan_inline(text)[0].multiple is multi

    def test_i1_colon_with_trailing_space(self):
        hits = scan_inline("零件變更：    作業變更： ")
        assert [(h.rule, h.label) for h in hits] == [("I1", "零件變更"), ("I1", "作業變更")]

    @pytest.mark.parametrize("paras,segs", [
        (["(H)問題H？□立即影響", " □中等影響  □較無影響", "(I)問題I：□甲□乙"], [[0, 1], [2]]),
        (["□A  □B", "□C  ", "□D  □其他___"], [[0, 1, 2]]),       # 中間只有一個選項的行也延續
        (["□ 本人同意", "□ 已閱讀"], [[0], [1]]),                  # 各自獨立的核取方塊不合併
        (["問題F?□是□否 (若是則注意)", "問題G?□是□否"], [[0], [1]]),
    ])
    def test_cell_segments(self, paras, segs):
        assert cell_segments(paras) == segs

    def test_multiline_options_merged_in_cell(self):
        doc = make_doc(make_table([["受文者", "□A  □B\n□C  \n□D  □其他____"]]))
        out = detect_rules(doc)
        assert [(c.detected_by, path(c)) for c in out] == [("I2", "受文者"), ("I5", "受文者／其他")]
        assert out[0].options == ["A", "B", "C", "D", "其他"] and para(out[0]) == 0
        assert para(out[1]) == 2
        assert "請確認是否可複選" in out[0].note

    def test_i5_label_from_its_own_paragraph_group(self):
        doc = make_doc(make_table([["事項", "(D)問題D□甲 □其他：(  )\n(I)問題I：□乙□丙"]]))
        labels = [path(c) for c in detect_rules(doc)]
        assert labels == ["事項／問題D", "事項／問題D／其他", "事項／問題I"]

    def test_left_label_is_parent_of_labelled_inline_fields(self):
        # ｜(B)等級｜軟體變更：　零件變更：｜→ 左側標籤是格內各欄位的上層
        doc = make_doc(make_table([["(B)\n等級", "軟體變更：    零件變更：    "]]))
        assert [path(c) for c in detect_rules(doc)] == ["等級／軟體變更", "等級／零件變更"]

    def test_left_label_not_parent_of_single_field_or_checkboxes(self):
        one = make_doc(make_table([["申請人", "姓名：____"]]))
        assert [path(c) for c in detect_rules(one)] == ["姓名"]
        boxes = make_doc(make_table([["案件種類", "□調閱承辦案件\n□調閱非承辦案件"]]))
        assert all("／" not in path(c) for c in detect_rules(boxes))

    @pytest.mark.parametrize("text,label,note", [
        ("二、變更說明：(需交代始末)", "變更說明", "提示：需交代始末"),
        ("一、變更項目(變更前/後)：", "變更項目(變更前/後)", None),
        ("註2：如需緊急處理者，則專人送簽。          ECN編號：", "ECN編號", None),
        ("(M)以事後諸葛角度提出日後矯正預防看法：", "以事後諸葛角度提出日後矯正預防看法", None),
    ])
    def test_scan_prompt(self, text, label, note):
        h = scan_prompt(text)
        assert h.label == label and h.note == note and h.span == (len(text.rstrip()), len(text))

    @pytest.mark.parametrize("text", ["說明：本表填寫後送人事單位", "姓名", "這是一段非常非常長而且以冒號結尾但根本不可能是欄位標籤的說明文字內容："])
    def test_scan_prompt_rejects(self, text):
        assert scan_prompt(text) is None

    def test_i6_in_title_cell_confidence(self):
        t = make_table([["一、變更項目：\n\n三、注意事項：", None, None], ["主旨", "", ""]],
                       merges=[(0, 0, 1, 3), (1, 1, 1, 2)])
        out = by_pos(detect_rules(make_doc(t)))
        assert out[(0, 0, 0)].detected_by == "I6" and out[(0, 0, 0)].confidence == "high"   # 下方有空段
        # 最後一段、標籤短（≤ 8）→ 高信心（351 份標準答案中這種寫法對 218、錯 1，多為「填寫日期*：」）
        assert out[(0, 0, 2)].label == "注意事項" and out[(0, 0, 2)].confidence == "high"

    def test_i6_paragraph_confidence(self):
        doc = make_doc("申請單          編號：", make_table([["姓名", ""]]), "說明：", "一、本表一式兩份")
        out = {c.label: c for c in detect_rules(doc)}
        assert out["編號"].confidence == "high"          # 下一個區塊是表格
        assert out["說明"].confidence == "low"           # 下一段是內文 → 可能只是段落標題
        assert "預設不啟用" in out["說明"].note


# ================================================================ 表格規則擴充

class TestTableExt:
    def test_t5_row_label_by_column_header(self):
        doc = make_doc(make_table([["文件", "收受日"], ["BOM(助理)", ""], ["圖面", ""]]))
        out = detect_rules(doc)
        assert [(c.detected_by, path(c), c.type) for c in out] == [
            ("T5", "BOM(助理)／收受日", "date"), ("T5", "圖面／收受日", "date")]

    def test_t5_other_headers_not_merged(self):
        # 欄標題是否為同一題的選項（急件／普通件）由 AI 判斷，規則每格一個欄位
        doc = make_doc(make_table([["文件", "急件", "普通件"], ["SOP", "", ""], ["BOM", "", ""]]))
        assert [path(c) for c in detect_rules(doc)] == ["SOP／急件", "SOP／普通件", "BOM／急件", "BOM／普通件"]

    def test_t5_needs_two_rows(self):
        doc = make_doc(make_table([["文件", "收受日"], ["BOM", ""]]))
        assert all(c.detected_by != "T5" for c in detect_rules(doc))

    def test_t5_not_for_plain_label_value_rows(self):
        # 一般「標籤｜空白｜標籤｜空白」表格：第一列不是欄標題，維持 T1
        doc = make_doc(make_table([["姓名", "", "部門", ""], ["電話", "", "職稱", ""]]))
        assert {c.detected_by for c in detect_rules(doc)} == {"T1"}

    def _signoff(self):
        rows = [["設計", None, "主管"], ["電設", "技管", ""], ["", "", None]]
        merges = [(0, 0, 1, 2), (1, 2, 2, 1)]
        return make_doc(make_table(rows, merges=merges))

    def test_column_header_not_used_as_left_label(self):
        out = detect_rules(self._signoff())
        assert {rc(c): c.label for c in out} == {
            (1, 2): "主管", (2, 0): "電設", (2, 1): "技管"}

    def test_duplicate_labels_qualified_by_parent_header(self):
        t = make_table([["電子製程", None, "機械製程", None], ["製程", "生管", "製程", "生管"], ["", "", "", ""]],
                       merges=[(0, 0, 1, 2), (0, 2, 1, 2)])
        assert [path(c) for c in detect_rules(make_doc(t))] == [
            "電子製程／製程", "電子製程／生管", "機械製程／製程", "機械製程／生管"]


# ================================================================ 區塊切分

class TestRegions:
    def test_split_at_section_rows(self):
        t = make_table([["姓名", "", "電話", ""],
                        ["(B)費用明細", None, None, None],
                        ["項目", "金額", "項目", "金額"],
                        ["相關單位會簽", None, "主管", ""]],
                       merges=[(1, 0, 1, 4), (3, 0, 1, 2)])
        doc = make_doc("申請單", t, "備註")
        assert [r.id for r in split_document(doc)] == ["P0-0", "T1:R1-R1", "T1:R2-R3", "T1:R4-R4", "P2-2"]

    def test_candidates_get_region(self):
        doc = make_doc(make_table([["姓名", ""], ["(B)其他", None], ["備註", ""]], merges=[(1, 0, 1, 2)]))
        assert [c.region for c in detect_rules(doc)] == ["T1:R1-R1", "T1:R2-R3"]

    def test_region_text(self):
        t = make_table([["姓名", "", None], ["說明", "□甲\n□乙", ""]], merges=[(0, 1, 1, 2)])
        doc = make_doc(t)
        text = region_text(doc, split_document(doc)[0])
        assert text.splitlines() == ["R1：C1「姓名」｜C2（跨1列×2欄）［空白］",
                                     "R2：C1「說明」｜C2「□甲⏎□乙」｜C3［空白］"]


# ================================================================ 低信心欄位

class TestConfidence:
    def test_low_confidence_disabled_and_not_saved(self):
        doc = make_doc("說明：", "一、本表一式兩份", make_table([["姓名", ""]]))
        fields = build_schema("x", doc, detect_rules(doc)).fields
        low = [f.id for f, _ in walk(fields) if f.confidence == "low"]
        assert low
        assert [f.id for f, _ in walk(fields) if not f.enabled] == low       # 新上傳：低信心預設不啟用
        assert not {f.id for f, _ in walk(enabled_only(fields))} & set(low)  # 儲存時不納入


# ================================================================ 標準答案（只用規則的回歸測試）

class TestEvaluate:
    def test_label_similarity_and_matching(self):
        assert label_sim("SOP（EL）", "SOP(EL)") == 1.0
        gold = [Item("問題D", "choice", "T1-R1-C15", 0), Item("問題D＿其他說明", "text", "T1-R1-C15", 0)]
        preds = [Item("問題D＿其他說明", "text", "T1-R1-C15", 0, ref="a"),
                 Item("問題D", "choice", "T1-R1-C15", 0, ref="b"),
                 Item("多的", "text", "T1-R2-C1", ref="c")]
        pairs, extra = match(gold, preds)
        assert [p.pred.ref for p in pairs] == ["b", "a"] and [e.ref for e in extra] == ["c"]


GOLDENS = find_goldens()
ALL_RULES = all_rules_config()   # 設定檔停用的規則（detect.disabled_rules）在個別測試中照樣測


@pytest.mark.parametrize("golden", GOLDENS, ids=[g.name for g in GOLDENS])
def test_golden_rules_only_baseline(golden):
    res = evaluate_rules(golden)
    floor = golden.data["baseline"]["rules_only"]
    assert res.enabled.precision >= floor["precision"], res.enabled.as_dict()
    assert res.enabled.recall >= floor["recall"], res.enabled.as_dict()


def test_ecn_template_is_parsed():
    ecn = [g for g in GOLDENS if g.name == "ECN"]
    assert ecn, "缺少 ECN 標準答案"
    doc = parse(ecn[0].template)
    assert any(isinstance(b, Paragraph) and "ECN編號" in b.text for b in doc.blocks)


# ---------------------------------------------------------------- I6：儲存格尾端的空段落

@pytest.mark.parametrize("trailing,expected", [(1, "high"), (0, "low")])
def test_prompt_followed_by_trailing_blank_paragraph(trailing, expected):
    """解析器去除尾端空段落時記錄段數；提示句後原本有空段落（填寫空間）→ 高信心。"""
    t = make_table([["(M)以事後諸葛角度提出日後矯正預防看法：" + "\n" * trailing], ["其他"]])
    assert t.cells[0].trailing_blank == trailing
    cands = [c for c in detect_rules(make_doc(t)) if c.detected_by == "I6"]
    assert len(cands) == 1 and cands[0].confidence == expected


def test_docx_parser_records_trailing_blank():
    doc = parse(GOLDEN_DIR / "ECN.docx")
    t = next(b for b in doc.blocks if not isinstance(b, Paragraph))
    m = next(c for c in t.cells if c.text.startswith("(M)"))
    assert m.paragraphs == ["(M)以事後諸葛角度提出日後矯正預防看法："] and m.trailing_blank == 1


# ---------------------------------------------------------------- 標籤長度（中英文共用上限）

@pytest.mark.parametrize("text,expected", [
    ("申請人", 3), ("以事後諸葛角度提出日後矯正預防看法", 17),     # 中文：每字 1（與原本字數相同）
    ("成品/在製品/物料料號", 11),                                  # 符號每字元 1
    ("Received Date", 3), ("Purchase Order No", 5),             # 英文：每詞 1 + 字元數 // 5
    ("PCB/CASE變更", 4),
])
def test_label_length(text, expected):
    from aieip.core.text_utils import label_length
    assert label_length(text) == expected


def test_english_label_within_limit_is_label():
    assert classify_text("Purchase Order No") == "label"
    assert classify_text("This form must be submitted and approved prior to purchase.") == "title"


# ---------------------------------------------------------------- 勾選框的其他寫法、多字選項

def test_bracket_and_alt_checkbox_marks():
    from aieip.core.text_utils import normalize_marks
    src = "[   ] Yes [ ] No"
    assert normalize_marks(src) == "□     Yes □   No" and len(normalize_marks(src)) == len(src)   # 長度不變
    assert normalize_marks("⁭ Faculty") == "□ Faculty"
    hits = scan_inline("Item is insurable property:  [   ] Yes [   ] No")
    assert [h.options for h in hits if h.rule == "I2"] == [["Yes", "No"]]


def test_multi_word_option_but_not_bracket_note():
    hits = scan_inline("Type of Request: □ Internal\t□ Other External\t□ Institutional Effectiveness")
    assert [h.options for h in hits if h.rule == "I2"] == [["Internal", "Other External", "Institutional Effectiveness"]]
    hits = scan_inline("(F)問題F?□是□否 (若是則業務注意)")
    assert [h.options for h in hits if h.rule == "I2"] == [["是", "否"]]


# ---------------------------------------------------------------- T6：填寫區在上、標籤在下

def test_t6_blank_above_label():
    t = make_table([["", ""], ["Requestor’s Signature / Date", "Remarks"]])
    cands = {c.label: c for c in detect_rules(make_doc(t), ALL_RULES)}
    sig = cands["Requestor’s Signature / Date"]
    assert sig.detected_by == "T6" and rc(sig) == (0, 0) and sig.confidence == "high"
    assert cands["Remarks"].confidence == "low"           # 不像簽核欄 → 低信心


# ---------------------------------------------------------------- I7：底線在上一段／在前，標籤在後

def test_i7_line_paragraph_then_labels():
    doc = make_doc("---------------------\t---------------------", "Person Making Request\tImmediate Supervisor")
    cands = [c for c in detect_rules(doc, ALL_RULES) if c.detected_by == "I7"]
    assert [(c.label, c.location.node) for c in cands] == [("Person Making Request", "P1"),
                                                            ("Immediate Supervisor", "P1")]


def test_i7_line_then_label_same_paragraph():
    cands = detect_rules(make_doc("____________________ Pastor’s Signature"), ALL_RULES)
    assert [(c.label, c.detected_by) for c in cands] == [("Pastor’s Signature", "I7")]


# ---------------------------------------------------------------- I1：沒有冒號的「標籤＋底線」

def test_i1_without_colon():
    labels = [h.label for h in scan_inline("Item ID ______________ Item Description____________")]
    assert labels == ["Item ID", "Item Description"]
    labels = [h.label for h in scan_inline("HIR Account No\t: H-50001-00-A0000 _____")]
    assert labels == ["HIR Account No"]                    # 冒號後是預填格式 → 取前一段


# ---------------------------------------------------------------- T7：預留文字

def test_t7_placeholder_list_under_heading():
    t = make_table([["收件者：\n收件者姓名\n公司名稱\n電話： 電話", "x"]])
    cands = [c for c in detect_rules(make_doc(t), ALL_RULES) if c.detected_by == "T7"]
    assert [(path(c), para(c), c.confidence) for c in cands] == [
        ("收件者／收件者姓名", 1, "low"), ("收件者／公司名稱", 2, "low"), ("收件者／電話", 3, "low")]


def test_t7_does_not_take_explanatory_text():
    t = make_table([["等級備註：(廠內)\nA級：成品/半成品均修改\nB級：半成品修改"]])
    assert not [c for c in detect_rules(make_doc(t), ALL_RULES) if c.detected_by == "T7"]


# ---------------------------------------------------------------- 第二輪規則：表格版面

def test_t4_yields_to_blank_below():
    t = make_table([["1. Branch/Dept:", "4. Date:"], ["", ""]])
    got = {c.label: (c.detected_by, rc(c)[0]) for c in detect_rules(make_doc(t))}
    assert got == {"Branch/Dept": ("T2", 1), "Date": ("T2", 1)}


def test_colon_headers_are_not_detail_table():
    t = make_table([["PROJECT NUMBER:", "PROJECT MANAGER:", "RESPONDER:"], ["", "", ""], ["", "", ""]])
    assert not [c for c in detect_rules(make_doc(t)) if c.type == "detail_table"]


def test_multi_row_detail_header_expanded():
    t = make_table([["No", "Details", "Type of Purchase", None],
                    [None, None, "Research", "Equipment"],
                    ["", "", "", ""], ["", "", "", ""]], merges=[(0, 0, 2, 1), (0, 1, 2, 1), (0, 2, 1, 2)])
    dt = [c for c in detect_rules(make_doc(t)) if c.type == "detail_table"]
    assert [path(ch) for ch in dt[0].children] == ["No", "Details", "Type of Purchase／Research",
                                                   "Type of Purchase／Equipment"]


def test_t8_checkbox_left_of_option():
    t = make_table([["Change Type", "", "Application", "", "Database"],
                    [None, "", "Hardware", "", "Network"]], merges=[(0, 0, 2, 1)])
    c = [c for c in detect_rules(make_doc(t), ALL_RULES) if c.detected_by == "T8"]
    assert [(x.label, x.options, rc(x)[1]) for x in c] == [
        ("Change Type", ["Application", "Database", "Hardware", "Network"], 1)]


def test_t8_not_for_label_blank_pairs():
    t = make_table([["Name", "", "Date", "", "Phone", ""]])
    assert not [c for c in detect_rules(make_doc(t), ALL_RULES) if c.detected_by == "T8"]


def test_filled_value_is_not_label():
    assert classify_text("Email: purchasing@example.com") == "title"
    assert classify_text("Phone: (A/C, No, Ext)") == "label"            # 括號說明不算已填值
    assert classify_text("軟體變更：    零件變更：    ") == "inline"


# ---------------------------------------------------------------- 第二輪規則：行內

def test_english_label_not_truncated():
    labels = [h.label for h in scan_inline("Name and Title of Person Making Request: ______ Check one: □ Faculty □ Staff")]
    assert labels[:2] == ["Name and Title of Person Making Request", "Check one"]


def test_format_prefix_and_caption_not_labels():
    labels = [h.label for h in scan_inline("Our Ref    : UM.C/625/1/HIR/ _____  or   HIR/MOHE/____")]
    assert labels == ["Our Ref"]
    labels = [h.label for h in scan_inline("Contact Person\t:  ______(name)______   ______(telephone number)______")]
    assert labels == ["Contact Person", "telephone number"]


@pytest.mark.parametrize("text,options", [
    ("Admin Department : Accept / Reject", ["Accept", "Reject"]),
    ("Yes / No", ["Yes", "No"]), ("是/否", ["是", "否"]),
    ("Faculty / Library / Admin /", ["Faculty", "Library", "Admin"]),
])
def test_slash_options(text, options):
    from aieip.core.detect.classify import find_slash_options
    assert find_slash_options(text).options == options


@pytest.mark.parametrize("text", ["Requestor’s Signature / Date", "Admin / Date", "Department/Office: _____",
                                  "成品/在製品/物料料號", "PCB/CASE變更", "Product / Service Requested"])
def test_slash_labels_are_not_options(text):
    from aieip.core.detect.classify import find_slash_options
    assert find_slash_options(text) is None


def test_slash_options_with_other_blank_across_paragraphs():
    t = make_table([["Frequency of Request", "One Time / Monthly /\n Yearly /_______________"]])
    got = {path(c): (c.type, c.options, para(c)) for c in detect_rules(make_doc(t))}
    assert got["Frequency of Request"] == ("choice", ["One Time", "Monthly", "Yearly"], 0)
    assert got["Frequency of Request／其他"][2] == 1


# ---------------------------------------------------------------- 英文型別推斷

@pytest.mark.parametrize("label,expected", [
    ("Requestor’s Signature / Date", "text"), ("Finance Approval / Date", "text"),   # 簽核欄優先於日期，型別是文字
    ("Approved BY", "text"), ("Need Date", "date"), ("Change needed by (date)", "date"),
    ("Unit Price", "number"), ("Number of Staff Hours", "number"), ("PO Number", "text"),
    ("Telephone", "text"), ("申請日期", "date"), ("主管", "text"),
    ("Date of Contractor Signature", "date"), ("DATE APPROVED", "date"),   # 以日期開頭 → 日期
    ("TOTAL APPROVED PETTY CASH", "number"), ("AMOUNT OF LEAVE APPROVED", "number"),   # 以數量開頭 → 數字
])
def test_english_type_inference(label, expected):
    from aieip.core.detect.type_infer import infer_type
    assert infer_type(label).type == expected


# ---------------------------------------------------------------- 第三輪：列高、字級、段落標題、預填內容

def _with_heights(t, heights):
    for row, h in zip(t.rows, heights):
        row.height = h
    return t


def test_tall_row_makes_prompt_high_confidence():
    t = _with_heights(make_table([["Description of the change:"], ["Requested by:"]]), [30.0, 13.0])
    got = {c.label: c.confidence for c in detect_rules(make_doc(t))}
    assert got["Description of the change"] == "high"


def test_tall_row_label_without_colon_is_field():
    t = _with_heights(make_table([["Reason for the change", None], ["Requested by", ""]], merges=[(0, 0, 1, 2)]),
                      [28.0, 13.0])
    got = {c.label: c.detected_by for c in detect_rules(make_doc(t))}
    assert got.get("Reason for the change") == "I6"


def test_large_font_text_is_title():
    t = make_table([["FOR INFORMATION", ""], ["RFI REQUESTER:", ""], ["DESIGN FIRM:", ""]])
    sizes = {"FOR INFORMATION": 18.0, "RFI REQUESTER:": 12.0, "DESIGN FIRM:": 12.0}
    for c in t.cells:
        c.font_size = sizes.get(c.text)
    labels = {c.label for c in detect_rules(make_doc(t))}
    assert "FOR INFORMATION" not in labels and {"RFI REQUESTER", "DESIGN FIRM"} <= labels


def test_section_heading_not_t1():
    t = make_table([["13.  Check Type of Funding", None, None, ""], ["Fiscal Year", "", None, None]],
                   merges=[(0, 0, 1, 3), (1, 1, 1, 3)])
    assert "Check Type of Funding" not in {c.label for c in detect_rules(make_doc(t))}


def test_prefilled_content_under_label():
    doc = parse(GOLDEN_DIR / "requisition-form-33.docx")
    got = {c.label: c.confidence for c in detect_rules(doc)}
    assert got["Ship-to Location"] == "low"                       # 下方是預設地址 → 低信心
    assert not any(l.startswith(("Marine Corp", "Arlington")) for l in got)   # 地址各行不是標籤


def test_trailing_label_after_blank():
    labels = [h.label for h in scan_inline("Assigned to:                                Date:")]
    assert labels == ["Assigned to", "Date"]


# ---------------------------------------------------------------- 二維表格：分組列、上層標題、格內小標題

def _groups_table(n_groups: int):
    rows, merges = [], []
    for g, name in enumerate(["Manager approval", "Director approval"][:n_groups]):
        r = g * 2
        rows += [["", name, "Signature", ""], [None, None, "Date", ""]]
        merges += [(r, 0, 2, 1), (r, 1, 2, 1)]
    return make_table(rows, merges)


class TestTwoDimensional:
    def test_row_groups_prefix_and_checkbox(self):
        out = detect_rules(make_doc(_groups_table(2)), ALL_RULES)
        assert [(path(c), c.type, c.detected_by) for c in out] == [
            ("Manager approval", "checkbox", "T9"),          # 勾選框就是群組本身，子欄位掛在它底下
            ("Manager approval／Signature", "text", "T1"),
            ("Manager approval／Date", "date", "T1"),          # 型別看欄位本身的標籤，不受群組名的 approval 影響
            ("Director approval", "checkbox", "T9"),
            ("Director approval／Signature", "text", "T1"),
            ("Director approval／Date", "date", "T1"),
        ]
        tree = build_schema("x", make_doc(_groups_table(2)), out).fields
        assert [(f.label, [ch.label for ch in f.children]) for f in tree] == [
            ("Manager approval", ["Signature", "Date"]), ("Director approval", ["Signature", "Date"])]

    def test_single_group_untouched(self):
        # 只有一組：不是重複的分組結構，不加群組名、不抓勾選框
        assert [c.label for c in detect_rules(make_doc(_groups_table(1)), ALL_RULES)] == ["Signature", "Date"]

    def test_duplicates_use_section_titles(self):
        t = make_table([["Request", None, None, None], ["Date", "", "Name", ""],
                        ["Implementation", None, None, None], ["Date", "", "By", ""]],
                       [(0, 0, 1, 4), (2, 0, 1, 4)])
        assert [path(c) for c in detect_rules(make_doc(t))] == ["Request／Date", "Name", "Implementation／Date", "By"]

    def test_duplicates_with_same_parent_kept(self):
        # 上層標題都一樣，接了也分不開 → 不加上層、不編號，由欄位樹上的位置區分
        t = make_table([["Vendors", None, None, None], ["Vendor", "", "Vendor", ""]], [(0, 0, 1, 4)])
        assert [path(c) for c in detect_rules(make_doc(t))] == ["Vendor", "Vendor"]

    def test_sub_labels_in_cells(self):
        t = make_table([["Purchase Cost", "QTY", "Amount", "Frequency", ""], ["Name", "", None, None, None]],
                       [(1, 1, 1, 4)])
        out = detect_rules(make_doc(t), ALL_RULES)
        assert [(path(c), c.type, c.confidence, c.detected_by) for c in out] == [
            ("Purchase Cost／QTY", "number", "low", "T10"), ("Purchase Cost／Amount", "number", "low", "T10"),
            ("Frequency", "text", "high", "T1"), ("Name", "text", "high", "T1")]

    def test_legend_row_not_sub_labels(self):
        # 列尾沒有另一組「標籤＋填寫位置」（代碼圖例）→ 不套用
        t = make_table([["Name", "", None], ["注意欄位", "F.H", "BHIK"]], [(0, 1, 1, 2)])
        assert [c.label for c in detect_rules(make_doc(t), ALL_RULES)] == ["Name"]


def test_disabled_rules_not_run():
    """設定檔 detect.disabled_rules 中的規則不執行：T6（填寫格在上、標籤在下）在預設設定下不產生欄位，全部啟用時才有。"""
    t = make_table([["", ""], ["Requestor's Signature / Date", "Admin / Date"]])
    assert not [c for c in detect_rules(make_doc(t)) if c.detected_by == "T6"]
    assert [c for c in detect_rules(make_doc(t), ALL_RULES) if c.detected_by == "T6"]
