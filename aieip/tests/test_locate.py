"""手動新增欄位（規則漏偵測）依標籤找位置（aieip/core/detect/locate.py）：找到的位置要和規則偵測的位置相同，取值結果也相同。"""
from __future__ import annotations

import pytest

from aieip.core.detect import detect_rules
from aieip.core.detect.locate import locate_label
from aieip.core.extract import extract_values
from aieip.core.parsers import parse, parse_bytes
from aieip.core.schema import Field, FormSchema, build_schema, walk
from aieip.tests.test_extract import _ecn_edit, _fill
from aieip.tools.evaluate import GOLDEN_DIR


@pytest.fixture(scope="module")
def ecn():
    path = GOLDEN_DIR / "ECN.docx"
    return path, parse(path)


def _rule_field(fields, label):
    return next(f for f, _ in walk(fields) if f.label == label)


@pytest.mark.parametrize("label", ["變更單位", "主旨", "變更說明"])
def test_same_location_as_rules(ecn, label):
    """整格（標籤右側空白格）、冒號結尾的提示句：第一個候選就是規則找到的位置。"""
    _, doc = ecn
    want = _rule_field(build_schema("ECN", doc, detect_rules(doc)).fields, label)
    hits = locate_label(doc, label, want.type)
    assert hits and hits[0].location.node.startswith(want.location.node.rsplit("/P", 1)[0])


def test_not_found_and_blank_label(ecn):
    _, doc = ecn
    assert locate_label(doc, "範本上沒有這段文字") == []
    assert locate_label(doc, "  ：") == []


def test_ignores_spaces_and_colon(ecn):
    _, doc = ecn
    assert locate_label(doc, "變 更 單 位：")[0].location == locate_label(doc, "變更單位")[0].location


def test_manual_fields_extract_like_rule_fields(ecn):
    """把規則偵測到的欄位換成手動新增、依標籤找位置的欄位：從同一份填好的文件取出相同的值。"""
    path, doc = ecn
    manual = []
    for i, label in enumerate(["變更單位", "主旨", "變更說明"]):
        hit = locate_label(doc, label)[0]
        manual.append(Field(id=f"m{i}", label=label, type="text", detected_by="manual", location=hit.location))
    filled = parse_bytes(_fill(path, _ecn_edit), "ECN.docx")
    schema = FormSchema(name="ECN", source_format="docx", source_filename="ECN.docx", fields=manual)
    ex = extract_values(schema, doc, filled, "doc-1")
    got = {f.label: f.value for f in ex.form.fields}
    assert got == {"變更單位": "品保部", "主旨": "更換電源模組供應商", "變更說明": "原供應商停產，改用新供應商。"}
