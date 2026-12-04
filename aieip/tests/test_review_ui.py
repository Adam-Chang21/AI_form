"""欄位覆核頁（左邊欄位樹、右邊編輯選取的節點）：以 Streamlit AppTest 操作。不需要 GPU（偵測只用規則）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from aieip.app.common import new_draft
from aieip.core import store
from aieip.core.detect import detect_rules
from aieip.core.parsers import parse
from aieip.core.schema import build_schema, walk
from aieip.tools.evaluate import GOLDEN_DIR

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "aieip" / "app" / "views" / "3_欄位覆核.py"


@pytest.fixture
def page(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    db = tmp_path / "app.db"
    monkeypatch.setattr(store, "default_db_path", lambda: db)
    path = GOLDEN_DIR / "報價單.docx"
    doc = parse(path)
    schema = build_schema("報價單", doc, detect_rules(doc), source_filename=path.name)
    at = AppTest.from_file(str(PAGE), default_timeout=60)
    at.session_state["draft"] = new_draft(name="報價單", filename=path.name, source=path.read_bytes(), doc=doc,
                                          fields=schema.fields)
    return at.run()


def _draft(at):
    return at.session_state["draft"]


def _node(at, label):
    return next(f for f, _ in walk(_draft(at)["fields"]) if f.label == label)


def _button(at, label):
    return next(b for b in at.button if b.label == label)


def test_tree_and_editor(page):
    at = page
    assert not at.exception
    d = _draft(at)
    assert d["selected"] == d["fields"][0].id
    g = _node(at, "收件者")                                       # 群組節點
    at.button(key=f"tree_{g.id}").click().run()
    assert not at.exception and _draft(at)["selected"] == g.id
    assert at.text_input(key=f"lb_{g.id}_{_draft(at)['ver']}").value == "收件者"
    assert at.selectbox(key=f"ty_{g.id}_{_draft(at)['ver']}").value == "群組"


def test_edit_label_and_enable(page):
    at = page
    f = _node(at, "銷售人員")
    at.button(key=f"tree_{f.id}").click().run()
    ver = _draft(at)["ver"]
    at.text_input(key=f"lb_{f.id}_{ver}").set_value("業務").run()
    at.toggle(key=f"en_{f.id}_{ver}").set_value(False).run()
    assert not at.exception
    f = next(x for x, _ in walk(_draft(at)["fields"]) if x.id == f.id)
    assert f.label == "業務" and not f.enabled


def test_move_add_delete(page):
    at = page
    g, f = _node(at, "收件者"), _node(at, "銷售人員")
    at.button(key=f"tree_{f.id}").click().run()
    at.selectbox(key=f"pa_{f.id}_{_draft(at)['ver']}").set_value(g.id).run()      # 搬到「收件者」底下
    assert not at.exception and _node(at, "銷售人員") in _node(at, "收件者").children
    _button(at, "➕ 子節點").click().run()
    new_id = _draft(at)["selected"]
    assert _node(at, "新欄位").id == new_id and _node(at, "新欄位") in _node(at, "銷售人員").children
    _button(at, "🗑️ 刪除").click().run()
    assert not at.exception and not any(x.id == new_id for x, _ in walk(_draft(at)["fields"]))


def test_manual_field_located_by_label(page):
    """規則漏偵測的欄位：刪掉後手動新增、輸入範本上的標籤，系統自動找到和原本相同的位置。"""
    at = page
    f = _node(at, "銷售人員")
    want = f.location
    at.button(key=f"tree_{f.id}").click().run()
    _button(at, "➕ 同層節點").click().run()
    new_id = _draft(at)["selected"]
    assert any("範本上找不到「新欄位」" in w.value for w in at.warning)
    at.text_input(key=f"lb_{new_id}_{_draft(at)['ver']}").set_value("銷售人員").run()
    assert not at.exception
    new = next(x for x, _ in walk(_draft(at)["fields"]) if x.id == new_id)
    assert new.location is not None and new.location.node == want.node


def test_save_keeps_tree(page):
    at = page
    _button(at, "💾 儲存").click().run()
    # 儲存後切回清單頁（st.switch_page）；單頁測試找不到其他頁面，只確認沒有驗證錯誤、已寫入資料庫
    assert not at.session_state["save_errors"] if "save_errors" in at.session_state else True
    assert all("Could not find page" in str(e.value) for e in at.exception)
    rec = store.load_form_type(store.list_form_types()[0].id)
    top = {f.label: f for f in rec.schema.fields}
    assert "收件者" not in top                     # 底下都是低信心（預設停用）→ 群組連同子節點都不儲存
    assert [c.label for c in top["明細表"].children] == ["數量", "描述", "單價", "項目合計"]
