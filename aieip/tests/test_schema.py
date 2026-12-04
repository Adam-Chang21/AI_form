"""Form Schema（欄位樹）：組樹、驗證規則、JSON 序列化與還原、SQLite 存取、覆核頁的樹操作（規格第 6、8 節）。"""
from __future__ import annotations

import pytest

from aieip.core import store
from aieip.core.config import get_config
from aieip.core.detect import detect_rules, llm_hooks
from aieip.core.ir import Paragraph
from aieip.core.models import Anchor, FieldCandidate, Location, Parent
from aieip.core.schema import Field, FormSchema, build_schema, build_tree, enabled_only, validate_schema, walk
from aieip.tests.conftest import make_doc, make_table


def _doc():
    return make_doc(make_table([["姓名", "", "性別", "□男 □女"], ["事由", None, None, None]],
                               merges=[(1, 0, 1, 4)]), "□ 本人同意")


def _field(fid="f01", label="姓名", type="text", loc=None, **kw):
    return Field(id=fid, label=label, type=type, location=loc or Location(node="T1/R1/C2"),
                 detected_by="T1", **kw)


def _schema(fields, name="請假單", fmt="docx"):
    return FormSchema(name=name, source_format=fmt, source_filename="a." + fmt, fields=fields)


def _cand(label, node, parents=(), **kw):
    return FieldCandidate(label=label, location=Location(node=node), detected_by="T1",
                          parents=[Parent(label=p, node=n) for p, n in parents], **kw)


# ================================================================ build_schema（組樹）

class TestBuildSchema:
    def test_serial_ids_and_defaults(self):
        doc = _doc()
        schema = build_schema("請假單", doc, detect_rules(doc), source_filename="a.docx")
        assert [f.id for f in schema.fields] == ["f01", "f02", "f03"]
        assert [f.label for f in schema.fields] == ["姓名", "性別", "本人同意"]
        assert all(not f.required for f in schema.fields)        # 本版預設全部不必填
        assert schema.source_format == "docx" and schema.schema_version == 2
        assert validate_schema(schema, doc) == []

    def test_detail_table_children(self):
        doc = make_doc(make_table([["日期", "金額"], ["", ""], ["", ""]]))
        schema = build_schema("報銷單", doc, detect_rules(doc))
        f = schema.fields[0]
        assert f.type == "detail_table" and [(c.id, c.label) for c in f.children] == [("f02", "日期"), ("f03", "金額")]
        assert f.blank_rows == 2

    def test_parents_become_groups(self):
        """上層標籤與位置相同的合併成同一個群組；標籤只留原文。"""
        tree = build_tree([
            _cand("公司名稱", "T1/R1/C1/P2", [("收件者", "T1/R1/C1/P1")]),
            _cand("電話", "T1/R1/C1/P3", [("收件者", "T1/R1/C1/P1")]),
            _cand("公司名稱", "T1/R1/C2/P2", [("收貨人", "T1/R1/C2/P1")]),
        ])
        assert [(f.label, f.type, [c.label for c in f.children]) for f in tree] == [
            ("收件者", "group", ["公司名稱", "電話"]), ("收貨人", "group", ["公司名稱"])]

    def test_same_label_different_parent_position_not_merged(self):
        tree = build_tree([_cand("Date", "T1/R2/C2", [("Approval", "T1/R1/C1")]),
                           _cand("Date", "T1/R4/C2", [("Approval", "T1/R3/C1")])])
        assert [f.label for f in tree] == ["Approval", "Approval"]

    def test_parent_that_is_a_field(self):
        """上層正好是另一個欄位（選擇題的「其他」說明、勾選框群組）→ 掛在那個欄位底下。"""
        tree = build_tree([
            _cand("假別", "T1/R1/C2/P1", type="choice", options=["事假", "其他"]),
            _cand("其他", "T1/R1/C2/P1", [("假別", "T1/R1/C2/P1")]),
        ])
        assert [(f.label, f.type, [c.label for c in f.children]) for f in tree] == [("假別", "choice", ["其他"])]

    def test_field_after_its_group_replaces_group(self):
        tree = build_tree([
            _cand("Signature", "T1/R1/C3", [("Manager approval", "T1/R1/C2")]),
            _cand("Manager approval", "T1/R1/C1", label_node="T1/R1/C2", type="checkbox"),
        ])
        assert [(f.label, f.type, [c.label for c in f.children]) for f in tree] == [
            ("Manager approval", "checkbox", ["Signature"])]

    def test_low_confidence_disabled_group_follows_children(self):
        tree = build_tree([_cand("姓名", "T1/R1/C1/P2", [("收件者", "T1/R1/C1/P1")], confidence="low")])
        assert not tree[0].enabled and not tree[0].children[0].enabled
        assert enabled_only(tree) == []


# ================================================================ validate_schema

class TestValidate:
    def test_ok(self):
        assert validate_schema(_schema([_field()]), _doc()) == []

    def test_name_blank(self):
        assert "表單名稱不可空白" in validate_schema(_schema([_field()], name="  "))

    def test_name_duplicate(self):
        errs = validate_schema(_schema([_field()]), existing_names=["請假單", "報銷單"])
        assert any("已存在" in e for e in errs)

    def test_label_blank_and_duplicate_id(self):
        errs = validate_schema(_schema([_field(label=" "), _field(label="b")]))
        assert any("標籤不可空白" in e for e in errs) and any("重複" in e for e in errs)

    def test_same_label_allowed(self):
        """同名欄位由樹上的位置區分，不算錯。"""
        assert validate_schema(_schema([_field("f01", "日期"), _field("f02", "日期")])) == []

    def test_choice_needs_two_options(self):
        errs = validate_schema(_schema([_field(type="choice", options=["男"])]))
        assert any("至少要有 2 個選項" in e for e in errs)
        assert validate_schema(_schema([_field(type="choice", options=["男", "女"])])) == []

    def test_detail_table_needs_child(self):
        errs = validate_schema(_schema([_field(type="detail_table")]))
        assert any("至少要有 1 個子欄位" in e for e in errs)

    def test_group(self):
        g = Field(id="f02", label="收件者", type="group", children=[_field("f03", "姓名")])
        assert validate_schema(_schema([g]), _doc()) == []                         # 群組可以沒有位置
        empty = Field(id="f02", label="收件者", type="group")
        assert any("底下沒有欄位" in e for e in validate_schema(_schema([empty])))

    def test_error_shows_path(self):
        g = Field(id="f02", label="收件者", type="group", children=[_field("f03", "電話", type="choice")])
        assert any("「收件者／電話」" in e for e in validate_schema(_schema([g])))

    @pytest.mark.parametrize("loc,msg", [
        (Location(node="T9/R1/C1"), "位置不存在"),
        (Location(node="T1/R6/C1"), "位置不存在"),
        (Location(node="T1/R1/C4/P5"), "位置不存在"),
        (Location(node="T1/R1/C4/P1", span=(0, 99)), "超出文字範圍"),
        (Location(node="T1/R1", span=(0, 1)), "只能用在段落或儲存格"),
        (Location(), "沒有指定位置"),
    ])
    def test_location_must_exist(self, loc, msg):
        errs = validate_schema(_schema([_field(loc=loc)]), _doc())
        assert any(msg in e for e in errs), errs

    def test_paragraph_location_ok(self):
        assert validate_schema(_schema([_field(loc=Location(node="P1", span=(0, 1)))]), _doc()) == []

    def test_pdf_manual_bbox(self):
        p = Paragraph(text="姓名", page=0, bbox=(72, 100, 96, 112))
        doc = make_doc(p, fmt="pdf", page_sizes=[(595.0, 842.0)])
        ok = _field(loc=Location(page=0, bbox=(100, 100, 300, 120)))
        assert validate_schema(_schema([ok], fmt="pdf"), doc) == []
        for loc in (Location(page=0, bbox=(100, 100, 700, 120)),      # 超出頁寬
                    Location(page=0, bbox=(300, 100, 100, 120)),      # 寬度為負
                    Location(page=3, bbox=(100, 100, 300, 120))):     # 頁碼不存在
            assert validate_schema(_schema([_field(loc=loc)], fmt="pdf"), doc)


# ================================================================ 走訪與路徑文字

class TestTree:
    def _tree(self):
        return _schema([
            Field(id="f01", label="收件者", type="group", children=[_field("f02", "姓名"), _field("f03", "電話")]),
            _field("f04", "明細", "detail_table", children=[
                Field(id="f05", label="Type of Purchase", type="group", children=[_field("f06", "Equipment")])]),
        ])

    def test_walk_and_paths(self):
        s = self._tree()
        assert [f.id for f in s.all_nodes()] == ["f01", "f02", "f03", "f04", "f05", "f06"]
        assert [f.id for f in s.all_fields()] == ["f02", "f03", "f04", "f06"]
        assert s.path_text("f03") == "收件者／電話" and s.parent_of("f03").id == "f01"

    def test_value_fields_and_detail_columns(self):
        from aieip.core.schema import detail_columns
        s = self._tree()
        assert [(f.id, p) for f, p in s.value_fields()] == [("f02", "收件者／姓名"), ("f03", "收件者／電話"),
                                                            ("f04", "明細")]
        assert [p for _, p in detail_columns(s.find("f04"))] == ["Type of Purchase／Equipment"]


# ================================================================ JSON

class TestJson:
    def test_roundtrip(self):
        f = _field(format_hint="phone", required=True, note="型別不確定",
                   loc=Location(node="T1/R1/C4/P1", span=(0, 5), page=0, bbox=(1.5, 2, 3, 4)),
                   anchor=Anchor(label_text="姓名", direction="right"))
        d = _field("f02", "明細", "detail_table", blank_rows=3, children=[_field("f03", "金額", "number")])
        g = Field(id="f04", label="收件者", type="group", children=[_field("f05", "電話")])
        schema = _schema([f, d, g])
        back = FormSchema.model_validate_json(schema.model_dump_json())
        assert back == schema
        assert back.fields[0].location.span == (0, 5) and back.fields[0].location.bbox == (1.5, 2, 3, 4)

    def test_unicode_kept(self):
        js = _schema([_field()]).model_dump_json()
        assert "請假單" in js and "姓名" in js

    def test_old_version_rejected(self):
        js = _schema([_field()]).model_dump()
        js["schema_version"] = 1
        with pytest.raises(ValueError, match="重新上傳"):
            FormSchema.model_validate(js)


# ================================================================ SQLite

@pytest.fixture
def db(tmp_path):
    return tmp_path / "t.db"


class TestStore:

    def test_update_and_rename(self, db):
        s = _schema([_field()])
        fid = store.save_form_type("請假單", b"x", s, db_path=db)
        created = store.load_form_type(fid, db_path=db).created_at
        s2 = _schema([_field(label="申請人", required=True)], name="請假單v2")
        assert store.save_form_type("請假單v2", b"y", s2, form_id=fid, db_path=db) == fid
        rec = store.load_form_type(fid, db_path=db)
        assert rec.name == "請假單v2" and rec.schema.fields[0].label == "申請人" and rec.schema.fields[0].required
        assert rec.template_bytes == b"y" and rec.created_at == created

    def test_tree_saved_and_field_count(self, db):
        g = Field(id="f01", label="收件者", type="group", children=[_field("f02", "姓名"), _field("f03", "電話")])
        fid = store.save_form_type("發票", b"x", _schema([g]), db_path=db)
        rec = store.load_form_type(fid, db_path=db)
        assert rec.schema.fields[0].children[1].label == "電話"
        assert next(s for s in store.list_form_types(db_path=db) if s.id == fid).field_count == 2   # 群組不算

    def test_duplicate_name(self, db):
        store.save_form_type("請假單", b"x", _schema([_field()]), db_path=db)
        with pytest.raises(store.DuplicateNameError):
            store.save_form_type("請假單", b"x", _schema([_field()]), db_path=db)
        assert store.name_exists("請假單", db_path=db)
        assert not store.name_exists("報銷單", db_path=db)

    def test_existing_names_excludes_self(self, db):
        a = store.save_form_type("A", b"x", _schema([_field()], name="A"), db_path=db)
        store.save_form_type("B", b"x", _schema([_field()], name="B"), db_path=db)
        assert store.existing_names(exclude_id=a, db_path=db) == ["B"]


# ================================================================ LLM 預留介面（規格第 9 節）

class TestLlmHooks:
    def test_no_switch_to_disable_ai(self):
        # AI 判斷是必要流程，設定檔不提供開關
        assert "enabled" not in get_config()["llm"]
        assert not hasattr(llm_hooks, "llm_enabled")

    def test_unimplemented_hooks_are_noops(self):
        doc = _doc()
        cands = detect_rules(doc)
        assert not hasattr(llm_hooks, "suggest_field_ids")          # 欄位不另外命名
        assert llm_hooks.find_missing_fields(doc, cands) == []
        assert llm_hooks.suggest_required("請假單", cands) == set()


# ================================================================ 覆核頁的樹操作

class TestReviewTree:
    def _fields(self):
        return [Field(id="f01", label="收件者", type="group", children=[_field("f02", "姓名"), _field("f03", "電話")]),
                _field("f04", "明細", "detail_table", children=[_field("f05", "金額")])]

    def test_move_and_parent_choices(self):
        from aieip.app.common import TOP, move, parent_choices
        fields = self._fields()
        assert "f02" not in parent_choices(fields, "f01") and parent_choices(fields, "f03")["f01"] == "收件者"
        assert move(fields, "f03", TOP)
        assert [f.id for f in fields] == ["f01", "f04", "f03"] and [c.id for c in fields[0].children] == ["f02"]
        assert move(fields, "f03", "f01") and [c.id for c in fields[0].children] == ["f02", "f03"]
        assert not move(fields, "f01", "f02")                        # 不能搬到自己的子孫底下

    def test_add_and_remove(self):
        from aieip.app.common import add_node, remove
        fields = self._fields()
        new = add_node(fields, "f04", True)
        assert new.id == "f06" and fields[1].children[-1] is new
        assert new.location == fields[1].location                   # 明細表的欄沿用明細表的位置
        sib = add_node(fields, "f02", False)
        assert [c.id for c in fields[0].children] == ["f02", sib.id, "f03"]
        assert remove(fields, "f01") is None and [f.id for f in fields] == ["f04"]

    def test_schema_from_draft_keeps_enabled_only(self):
        from aieip.app.common import new_draft, schema_from_draft
        fields = self._fields()
        fields[0].children[1].enabled = False
        d = new_draft(name="t", filename="a.docx", source=b"", doc=_doc(), fields=fields)
        s = schema_from_draft(d)
        assert [f.id for f, _ in walk(s.fields)] == ["f01", "f02", "f04", "f05"]
