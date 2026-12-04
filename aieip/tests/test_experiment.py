"""實驗工具（aieip/tools/experiment.py）：題目數量，以及程式用的提示詞和實驗選出的問法一致。不需要 GPU。"""
from __future__ import annotations

import pytest

from aieip.tools.experiment import CURRENT, build_questions, single_prompt


# 11-06～11-21 實驗所用的標準答案（ECN 已移出，留作驗證）。題目數量對應 docs/experiments 的紀錄；
# 2026-11-25 之後加入的標準答案（template/collected 來源）不在這組裡。
EXPERIMENT_GOLDENS = (
    "request-for-information-template-04", "request-for-information-template-05",
    "request-for-information-template-12", "request-for-information-template-23",
    "requisition-form-04", "requisition-form-05", "requisition-form-33", "requisition-form-36",
    "requisition-form-43", "公司名稱", "報價單",
)


@pytest.fixture(scope="module")
def questions():
    from aieip.tools.evaluate import find_goldens
    return build_questions(find_goldens(list(EXPERIMENT_GOLDENS)))


def _scored(qs, kind):
    return [q for q in qs if q["kind"] == kind and q["scored"]]


def test_question_counts(questions):
    gold = lambda qs, a: sum(q["gold"] == a for q in qs)  # noqa: E731
    # 勾選矩陣：明細表欄標題的負例
    m = _scored(questions, "matrix")
    assert (len(m), gold(m, "yes"), gold(m, "no")) == (6, 0, 6)
    # 規則不確定的欄位：含「列標題＋格內小標題」（Purchase Cost－QTY／Amount）
    # 2026-11-26 調整規則後：短提示句改為高信心，原本答 yes 的部分題目不再是低信心（docs/experiments/2026-11-26-rule-tuning）
    k = _scored(questions, "keep")
    assert (len(k), gold(k, "yes"), gold(k, "no")) == (27, 20, 7)
    mu = _scored(questions, "multiple")
    assert (len(mu), gold(mu, "yes")) == (11, 0)
    t = _scored(questions, "type")
    # 2026-12-03 拿掉簽名型別（併入文字）後，原本簽名和文字不一致的 3 題變成一致（docs/experiments/2026-12-03-remove-signature）
    assert (len(t), sum(q["rule_type"] != q["gold"] for q in t)) == (60, 10)


@pytest.mark.parametrize("kind", sorted(CURRENT))
def test_program_prompt_is_chosen_method(questions, kind):
    """第 2 版提示詞（aieip/tools/legacy_prompts.py，2026-12-03 以前實際流程使用）和 2026-11-06 實驗的問法逐字相同。
    實際流程改用第 3 版後，對照實驗紀錄的檢查在 test_llm_flow.py。"""
    method = CURRENT[kind][1]
    qs = [q for q in questions if q["kind"] == kind and q.get("program_prompt")]
    if not qs:
        pytest.skip("標準答案範本中沒有程式會問的這類題目")
    for q in qs:
        assert single_prompt(q, method)[0] == q["program_prompt"]


@pytest.mark.parametrize("kind", ["keep", "multiple", "type"])
def test_vlm_reason_order(questions, kind):
    """VLM 實驗要求理由時：提示詞列出 reason，JSON 欄位順序決定先答還是先寫理由。"""
    from aieip.tools.vlm_experiment import METHOD_OF, with_reason
    q = next(q for q in questions if q["kind"] == kind)
    prompt, schema = single_prompt(q, METHOD_OF[kind])
    assert with_reason(prompt, schema, None) == (prompt, schema)
    after_p, after_s = with_reason(prompt, schema, "after")
    before_p, before_s = with_reason(prompt, schema, "before")
    assert list(after_s["properties"]) == [*schema["properties"], "reason"]
    assert list(before_s["properties"]) == ["reason", *schema["properties"]]
    assert set(after_s["required"]) == set(after_s["properties"])
    assert "只回答 yes 或 no" not in after_p and "以 JSON 回答：answer（yes 或 no）" in after_p
    assert "以 JSON 回答：reason（" in before_p and after_p.split("\n")[1:] == prompt.split("\n")[1:]


def test_field_marks_keep_text(questions, tmp_path):
    """紅框位置：在 Word 範本上塗色只加底色，解析出來的文字不變；每個位置都塗到。"""
    import docx

    from aieip.core.parsers import parse
    from aieip.tools.evaluate import find_goldens
    from aieip.tools.field_marks import color, mark
    from aieip.tools.vlm_experiment import METHOD_OF, _loc_key
    for g in find_goldens(list(EXPERIMENT_GOLDENS)):
        qs = [q for q in questions if q["doc"] == g.name and q["kind"] in METHOD_OF]
        keys = list(dict.fromkeys(_loc_key(q) for q in qs))
        if not keys:
            continue
        out = tmp_path / f"{g.name}.docx"
        mark(g.template, out, [dict(zip(("block", "row", "col", "paragraph", "span"), k)) for k in keys])
        before, after = parse(g.template), parse(out)
        assert [b.model_dump() for b in before.blocks] == [b.model_dump() for b in after.blocks], g.name
        xml = docx.Document(str(out)).element.xml
        assert all(f'w:fill="{color(i)}"' in xml for i in range(len(keys))), g.name


@pytest.mark.parametrize("kind", ["keep", "multiple", "type"])
def test_vlm_image_only_prompt(questions, kind):
    """只給畫面：不含解析器整理的文字；先描述看到什麼、再寫理由、再回答。"""
    from aieip.tools.vlm_experiment import condition_prompt
    q = next(q for q in questions if q["kind"] == kind and q["own"] != "（空白）")
    prompt, schema = condition_prompt(q, "image")
    assert "所在文字" not in prompt and q["own"] not in prompt and f"「{q['label']}」" not in prompt
    assert list(schema["properties"])[:3] == ["seen", "reason", "answer"]
    both, bs = condition_prompt(q, "both")
    assert "所在文字" in both and list(bs["properties"])[:3] == ["seen", "reason", "answer"]


def test_vlm_position_direction_and_prompts():
    """相對位置測試：方向只在另一軸有重疊時才算；提示詞不含任何框裡的文字。"""
    from aieip.tools.vlm_position import direction, prompts
    f = [100, 100, 200, 120]
    assert direction([20, 102, 90, 118], f) == "左" and direction([210, 95, 260, 110], f) == "右"
    assert direction([120, 60, 180, 90], f) == "上" and direction([100, 130, 150, 150], f) == "下"
    assert direction([20, 60, 90, 90], f) is None                      # 斜方向不問
    s = {"boxes": [{"color": "藍", "text": "Date", "is_label": True, "dir": "左"},
                   {"color": "綠", "text": "Answer By", "is_label": False, "dir": "右"},
                   {"color": "紫", "text": "RFI No", "is_label": False, "dir": None}]}
    ps = prompts(s)
    assert [k for k, *_ in ps] == ["read", "dir", "dir", "assoc"]
    assert all("Date" not in p and "Answer" not in p for _, p, _, _ in ps)
    assert ps[-1][3] == "藍" and ps[-1][2]["properties"]["answer"]["enum"] == ["藍", "綠", "紫"]
