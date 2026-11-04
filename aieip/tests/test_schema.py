"""Form Schema：驗證規則、JSON 序列化與還原、SQLite 存取（規格第 6、8 節）。"""
from __future__ import annotations

import pytest

from aieip.core import store
from aieip.core.config import get_config
from aieip.core.detect import detect_fields, llm_hooks
from aieip.core.ir import Paragraph
from aieip.core.models import Anchor, Location
from aieip.core.parsers import parse, parse_bytes
from aieip.core.schema import Field, FormSchema, build_schema, validate_schema
from aieip.tests.conftest import make_doc, make_table


def _doc():
    return make_doc(make_table([["姓名", "", "性別", "□男 □女"], ["事由", None, None, None]],
                               merges=[(1, 0, 1, 4)]), "□ 本人同意")


def _field(fid="f01", label="姓名", type="text", loc=None, **kw):
    return Field(id=fid, label=label, type=type, location=loc or Location(block=0, row=0, col=1),
                 detected_by="T1", **kw)


def _schema(fields, name="請假單", fmt="docx"):
    return FormSchema(name=name, source_format=fmt, source_filename="a." + fmt, fields=fields)


# ================================================================ build_schema

class TestBuildSchema:
    def test_serial_ids_and_defaults(self):
        doc = _doc()
        schema = build_schema("請假單", doc, detect_fields(doc), source_filename="a.docx")
        assert [f.id for f in schema.fields] == ["f01", "f02", "f03"]
        assert [f.label for f in schema.fields] == ["姓名", "性別", "本人同意"]
        assert all(not f.required for f in schema.fields)        # 本版預設全部不必填
        assert schema.source_format == "docx" and schema.schema_version == 1
        assert validate_schema(schema, doc) == []

    def test_detail_table_children_ids(self):
        doc = make_doc(make_table([["日期", "金額"], ["", ""], ["", ""]]))
        schema = build_schema("報銷單", doc, detect_fields(doc))
        f = schema.fields[0]
        assert f.type == "detail_table" and [c.id for c in f.children] == ["f01_01", "f01_02"]
        assert f.blank_rows == 2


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

    def test_choice_needs_two_options(self):
        errs = validate_schema(_schema([_field(type="choice", options=["男"])]))
        assert any("至少要有 2 個選項" in e for e in errs)
        assert validate_schema(_schema([_field(type="choice", options=["男", "女"])])) == []

    def test_detail_table_needs_child(self):
        errs = validate_schema(_schema([_field(type="detail_table")]))
        assert any("至少要有 1 個子欄位" in e for e in errs)

    @pytest.mark.parametrize("loc,msg", [
        (Location(block=9, row=0, col=0), "位置不存在"),
        (Location(block=0, row=5, col=0), "不存在"),
        (Location(block=0), "缺少列或欄"),
        (Location(block=0, row=0, col=3, paragraph=4), "段落不存在"),
        (Location(block=0, row=0, col=3, paragraph=0, span=(0, 99)), "超出文字範圍"),
        (Location(block=1, row=0, col=0), "指向段落"),
        (Location(), "沒有指定位置"),
    ])
    def test_location_must_exist(self, loc, msg):
        errs = validate_schema(_schema([_field(loc=loc)]), _doc())
        assert any(msg in e for e in errs), errs

    def test_merged_cell_location_ok(self):
        # (1,2) 落在合併儲存格內，cell_at 可找到 → 合法
        assert validate_schema(_schema([_field(loc=Location(block=0, row=1, col=2))]), _doc()) == []

    def test_pdf_manual_bbox(self):
        p = Paragraph(index=0, text="姓名", page=0, bbox=(72, 100, 96, 112))
        doc = make_doc(p, fmt="pdf", page_sizes=[(595.0, 842.0)])
        ok = _field(loc=Location(page=0, bbox=(100, 100, 300, 120)))
        assert validate_schema(_schema([ok], fmt="pdf"), doc) == []
        for loc in (Location(page=0, bbox=(100, 100, 700, 120)),      # 超出頁寬
                    Location(page=0, bbox=(300, 100, 100, 120)),      # 寬度為負
                    Location(page=3, bbox=(100, 100, 300, 120))):     # 頁碼不存在
            assert validate_schema(_schema([_field(loc=loc)], fmt="pdf"), doc)


# ================================================================ JSON

class TestJson:
    def test_roundtrip(self):
        f = _field(format_hint="phone", required=True, note="型別不確定",
                   loc=Location(block=0, row=0, col=3, paragraph=0, span=(0, 5), page=0, bbox=(1.5, 2, 3, 4)),
                   anchor=Anchor(label_text="姓名", direction="right"))
        d = _field("f02", "明細", "detail_table", blank_rows=3, children=[_field("f02_01", "金額", "number")])
        schema = _schema([f, d])
        back = FormSchema.model_validate_json(schema.model_dump_json())
        assert back == schema
        assert back.fields[0].location.span == (0, 5) and back.fields[0].location.bbox == (1.5, 2, 3, 4)

    def test_unicode_kept(self):
        js = _schema([_field()]).model_dump_json()
        assert "請假單" in js and "姓名" in js


# ================================================================ SQLite

@pytest.fixture
def db(tmp_path):
    return tmp_path / "t.db"


class TestStore:
    def test_save_load_list_delete(self, db, fx):
        path = fx("docx_leave.docx")
        data = path.read_bytes()
        doc = parse(path)
        schema = build_schema("請假單", doc, detect_fields(doc), source_filename=path.name)
        fid = store.save_form_type("請假單", data, schema, db_path=db)

        rec = store.load_form_type(fid, db_path=db)
        assert rec.name == "請假單" and rec.template_bytes == data and rec.source_format == "docx"
        assert rec.schema == schema                                    # 儲存後重新開啟，內容完全一致
        # 由 template_blob 重新解析，位置仍然有效
        assert validate_schema(rec.schema, parse_bytes(rec.template_bytes, rec.source_filename)) == []

        items = store.list_form_types(db_path=db)
        assert [(i.name, i.source_filename, i.field_count) for i in items] == [
            ("請假單", "docx_leave.docx", len(schema.fields))]

        assert store.delete_form_type(fid, db_path=db)
        assert store.load_form_type(fid, db_path=db) is None and store.list_form_types(db_path=db) == []

    def test_update_and_rename(self, db):
        s = _schema([_field()])
        fid = store.save_form_type("請假單", b"x", s, db_path=db)
        created = store.load_form_type(fid, db_path=db).created_at
        s2 = _schema([_field(label="申請人", required=True)], name="請假單v2")
        assert store.save_form_type("請假單v2", b"y", s2, form_id=fid, db_path=db) == fid
        rec = store.load_form_type(fid, db_path=db)
        assert rec.name == "請假單v2" and rec.schema.fields[0].label == "申請人" and rec.schema.fields[0].required
        assert rec.template_bytes == b"y" and rec.created_at == created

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

    def test_pdf_roundtrip(self, db, fx):
        path = fx("pdf_leave.pdf")
        doc = parse(path)
        schema = build_schema("PDF請假單", doc, detect_fields(doc), source_filename=path.name)
        fid = store.save_form_type(schema.name, path.read_bytes(), schema, db_path=db)
        rec = store.load_form_type(fid, db_path=db)
        assert rec.schema == schema
        assert validate_schema(rec.schema, parse_bytes(rec.template_bytes, rec.source_filename)) == []


# ================================================================ LLM 預留介面（規格第 9 節）

class TestLlmHooks:
    def test_disabled_by_default(self):
        assert get_config()["llm"]["enabled"] is False
        assert not llm_hooks.llm_enabled()

    def test_hooks_are_noops(self):
        doc = _doc()
        cands = detect_fields(doc)
        assert llm_hooks.suggest_field_ids([c.label for c in cands]) is None
        assert llm_hooks.infer_types(cands, doc) is cands
        assert llm_hooks.find_missing_fields(doc, cands) == []
        assert llm_hooks.suggest_required("請假單", cands) == set()
