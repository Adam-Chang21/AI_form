"""審核規則與文件審核頁面：規則存取、編輯器 ↔ 規則、取到的值 ↔ 核對表格、AI 起草（FakeClient）、頁面。不需要 GPU。"""
from __future__ import annotations

from pathlib import Path

import pytest

from aieip.app.audit_ui import rule_to_state, state_to_rule, table_warnings, text_to_value, value_to_text
from aieip.core import store
from aieip.core.audit import RuleSet, load_ruleset, load_template, template_from_schema
from aieip.core.audit.draft import DRAFT_CHECKS, draft_rule, next_rule_id, rule_from_draft
from aieip.core.audit.models import FieldValue, FormTemplate, Rule, TemplateField
from aieip.core.detect import detect_rules
from aieip.core.llm import FakeClient
from aieip.core.parsers import parse
from aieip.core.schema import build_schema
from aieip.tools.evaluate import GOLDEN_DIR

DEMO = Path(__file__).parent / "audit_demo"
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def ecn_schema():
    doc = parse(GOLDEN_DIR / "ECN.docx")
    return build_schema("ECN", doc, detect_rules(doc))


def fid(schema, path: str) -> str:
    """欄位的流水號（規則用它指欄位），依路徑文字找。"""
    return next(f.id for f, p in schema.value_fields() if p == path)


def _rule(**kw) -> Rule:
    base = dict(id="R001", form_type="ECN", fields=["主旨"], text="主旨要填", executor="program",
                check={"kind": "required", "params": {}}, severity="must")
    return Rule.model_validate({**base, **kw})


# ---------------------------------------------------------------- 規則存取

class TestStore:
    def test_round_trip_and_version(self, tmp_path, ecn_schema):
        db = tmp_path / "t.db"
        fid = store.save_form_type("ECN", b"x", ecn_schema, db_path=db)
        assert store.load_ruleset(fid, db_path=db) is None
        saved = store.save_ruleset(fid, RuleSet(form_type="ECN", rules=[_rule()]), db_path=db)
        got = store.load_ruleset(fid, db_path=db)
        assert got.rules[0].text == "主旨要填" and got.version == saved.version != ""
        assert store.rule_counts(db_path=db) == {fid: 1}

    def test_renamed_form_type(self, tmp_path, ecn_schema):
        db = tmp_path / "t.db"
        fid = store.save_form_type("ECN", b"x", ecn_schema, db_path=db)
        store.save_ruleset(fid, RuleSet(form_type="ECN", rules=[_rule()]), db_path=db)
        store.save_form_type("設計變更單", b"x", ecn_schema, form_id=fid, db_path=db)
        got = store.load_ruleset(fid, db_path=db)
        assert got.form_type == "設計變更單" and got.rules[0].form_type == "設計變更單"

    def test_deleted_with_form_type(self, tmp_path, ecn_schema):
        db = tmp_path / "t.db"
        fid = store.save_form_type("ECN", b"x", ecn_schema, db_path=db)
        store.save_ruleset(fid, RuleSet(form_type="ECN", rules=[_rule()]), db_path=db)
        store.delete_form_type(fid, db_path=db)
        assert store.rule_counts(db_path=db) == {}


# ---------------------------------------------------------------- 編輯器 ↔ 規則

@pytest.mark.parametrize("demo", ["ecn", "commission"])
def test_editor_round_trip_demo_rules(demo):
    """示範規則（程式、AI、事實抽取各種寫法）轉成編輯器的值再轉回來，內容不變。"""
    tpl = load_template(DEMO / "templates" / f"{demo}.json")
    rs = load_ruleset(DEMO / "rules" / f"{demo}_demo.json")
    for r in rs.rules:
        state = rule_to_state(r.model_dump(mode="json"))
        back, errs = state_to_rule(state, rs.form_type, tpl)
        assert errs == [], (r.id, errs)
        a, b = r.model_dump(mode="json"), back.model_dump(mode="json")
        if r.executor != "program":
            a["severity"] = b["severity"] = "suggest"          # AI 規則一律建議補
        assert a == b, r.id


def test_editor_errors(ecn_schema):
    tpl = template_from_schema(ecn_schema)
    st = rule_to_state({"id": "R001", "text": "數量範圍", "executor": "program", "fields": ["主旨"],
                        "check": {"kind": "number_range", "params": {}}})
    st["re_min"] = "abc"
    rule, errs = state_to_rule(st, "ECN", tpl)
    assert rule is None and errs == ["下限「abc」不是數字"]
    st["re_min"], st["re_fields"] = "", ["不存在的欄位"]
    rule, errs = state_to_rule(st, "ECN", tpl)
    assert rule is None and "用到不存在的欄位 ID：不存在的欄位" in errs
    assert "number_range 至少要給 min 或 max" in errs


def test_table_warning(ecn_schema):
    tpl = template_from_schema(ecn_schema)
    t = fid(ecn_schema, "物料庫存狀況")
    r = _rule(fields=[t], check={"kind": "number_range", "params": {"min": 0}})
    assert table_warnings(r, tpl) and not table_warnings(_rule(fields=[t]), tpl)


# ---------------------------------------------------------------- 取到的值 ↔ 核對表格

def test_value_text_round_trip():
    cb = FieldValue(id="同意", type="checkbox", value=True, raw_text="已勾選")
    assert value_to_text(cb) == "已勾選"
    assert text_to_value(cb, "").value is None and text_to_value(cb, "V").value is True
    multi = FieldValue(id="受文者", type="multi_choice", value=["品保", "生管"])
    assert value_to_text(multi) == "品保、生管"
    assert text_to_value(multi, "品保、倉管").value == ["品保", "倉管"]
    one = FieldValue(id="問題F", type="choice", value="是")
    assert text_to_value(one, "否").value == "否" and text_to_value(one, " ").value is None
    assert text_to_value(one, None).value is None and text_to_value(one, float("nan")).value is None


# ---------------------------------------------------------------- AI 起草

class TestDraft:
    def test_draft_with_fake_model(self, ecn_schema):
        tpl = template_from_schema(ecn_schema)
        f, s = fid(ecn_schema, "問題F"), fid(ecn_schema, "等級／軟體變更")
        fake = FakeClient(lambda p: {"executor": "program", "fields": [f, s], "check_kind": "required_if",
                                     "allowed": [], "min": "", "max": "", "pattern": "", "equals": "是",
                                     "percent": False, "question": "", "severity": "must", "message": "請填軟體變更"})
        rule, probs = draft_rule("問題F選是的時候要填軟體變更", tpl, fake, "R007")
        assert probs == []
        assert (rule.id, rule.fields, rule.check.kind, rule.check.params) == (
            "R007", [f, s], "required_if", {"equals": "是"})
        # 欄位清單列出「編號：路徑文字」，模型回答編號
        assert f"- {fid(ecn_schema, '主旨')}：主旨（text）" in fake.prompts[0]
        assert "規則：問題F選是的時候要填軟體變更" in fake.prompts[0]

    def test_ai_rule_is_suggest(self):
        tpl = FormTemplate(form_type="X", fields=[TemplateField(id="說明")])
        r = rule_from_draft({"executor": "ai", "fields": ["說明"], "question": "說明有寫原因嗎？", "severity": "must"},
                            "說明要寫原因", "R001", tpl)
        assert (r.executor, r.question, r.severity.value) == ("ai", "說明有寫原因嗎？", "suggest")

    def test_bad_answer(self, ecn_schema):
        rule, probs = draft_rule("x", template_from_schema(ecn_schema), FakeClient(lambda p: None), "R001")
        assert rule is None and probs

    def test_lookup_not_offered_and_ids(self):
        assert "lookup_match" not in DRAFT_CHECKS
        assert next_rule_id(["R001", "R002"]) == "R003"


# ---------------------------------------------------------------- 頁面

@pytest.fixture
def app_db(tmp_path, monkeypatch, ecn_schema):
    db = tmp_path / "app.db"
    monkeypatch.setattr(store, "default_db_path", lambda: db)
    fid = store.save_form_type("ECN", (GOLDEN_DIR / "ECN.docx").read_bytes(), ecn_schema)
    return fid


def _page(name: str):
    from streamlit.testing.v1 import AppTest
    return AppTest.from_file(str(ROOT / "aieip" / "app" / "views" / name), default_timeout=30)


def test_rules_page_manual_rule(app_db, ecn_schema):
    at = _page("4_審核規則.py").run()
    assert not at.exception
    at.text_area(key="new_rule_text").set_value("主旨一定要填").run()
    next(b for b in at.button if b.label == "手動建立").click().run()
    subject = fid(ecn_schema, "主旨")
    at.multiselect(key="re_fields").set_value([subject]).run()
    next(b for b in at.button if b.label == "儲存規則").click().run()
    assert not at.exception
    rs = store.load_ruleset(app_db)
    assert [(r.id, r.text, r.fields, r.check.kind) for r in rs.rules] == [("R001", "主旨一定要填", [subject], "required")]


def test_audit_page_needs_rules(app_db):
    at = _page("5_文件審核.py").run()
    assert not at.exception
    assert any("還沒有啟用的審核規則" in w.value for w in at.warning)
