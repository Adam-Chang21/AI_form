"""AI 判斷（勾選矩陣、規則不確定的欄位、能不能複選）：以 FakeClient 測試，不需要 GPU。
需要本機 Ollama 的整合測試標記為 llm，預設略過，以 `pytest -m llm` 執行。
提示詞和實驗紀錄逐字相同的檢查在 test_llm_flow.py。
"""
from __future__ import annotations

import io
import json
import urllib.error

import pytest

from aieip.core.config import get_config
from aieip.core.detect import detect_fields, detect_rules
from aieip.core.llm import FakeClient, LLMUnavailableError, OllamaClient, get_client, review
from aieip.core.llm import client as client_mod
from aieip.core.llm.prompts import IMAGE_NOTE, block_prompt, matrix_prompt, multiple_prompt, prompt_label
from aieip.tools import legacy_prompts
from aieip.core.parsers import parse
from aieip.tools.evaluate import GOLDEN_DIR

from .conftest import make_doc, make_table

YES_NO = {"type": "object", "properties": {"answer": {"type": "string", "enum": ["yes", "no"]}}, "required": ["answer"]}
MULTI_Q = "這些選項可以同時勾選多個嗎？"
BLOCK_Q = "屬於表單的哪一種區塊？"
TYPE_Q = "要填的資料是哪一種？"


def _client(matrix: bool = False, keep: set[str] = frozenset(), multiple: set[str] = frozenset(),
            block_no: str = "說明文字") -> FakeClient:
    """matrix：勾選矩陣題回答 yes；keep：標籤在此集合中的低信心題回答「基本資料」，其他回答 block_no；
    multiple：標籤在此集合中的選擇題回答可複選。"""
    def has(p: str, labels) -> bool:
        return any(f"「{k}」" in p for k in labels)

    def answer(p: str) -> dict:
        if p.startswith("表格的一列中"):
            return {"purpose": "關係", "answer": "yes" if matrix else "no"}
        if MULTI_Q in p:
            return {"purpose": "關係", "answer": "yes" if has(p, multiple) else "no"}
        if BLOCK_Q in p:
            return {"reason": "依據", "answer": "基本資料" if has(p, keep) else block_no}
        raise AssertionError(p)
    return FakeClient(answer)


@pytest.fixture(scope="module")
def ecn():
    return parse(GOLDEN_DIR / "ECN.docx")


def _dump(cands):
    return [c.model_dump() for c in cands]


# ---------------------------------------------------------------- AI 階段不可關閉；連不上就報錯

class TestMandatory:
    def test_always_asks(self, ecn):
        fake = _client()
        detect_fields(ecn, llm_client=fake)
        assert fake.prompts

    def test_unreachable_raises(self, ecn, monkeypatch):
        def refuse(req, timeout):
            raise urllib.error.URLError("refused")
        monkeypatch.setattr(client_mod.urllib.request, "urlopen", refuse)
        with pytest.raises(LLMUnavailableError, match="連不上 AI 模型"):
            detect_fields(ecn)                      # 省略 client：依設定檔連線

    def test_invalid_answer_keeps_rule_result(self, ecn):
        fake = FakeClient(lambda p: {"reason": "r", "purpose": "p", "answer": "maybe"})   # 單題格式錯誤：該題保留規則結果
        out = detect_fields(ecn, llm_client=fake)
        assert fake.prompts
        assert _dump(out) == _dump(detect_rules(ecn))

    def test_budget_exhausted_raises(self, ecn):
        fake = _client(matrix=True, keep={"等級備註"})
        with pytest.raises(LLMUnavailableError, match="整體時限"):
            review(ecn, detect_rules(ecn), fake, total_timeout_s=0)
        assert fake.prompts == []

    def test_progress_counts_every_question(self, ecn):
        """進度回報的題數和實際問的題數一致，已完成數只增不減，最後一次回報是全部問完。"""
        fake = _client(matrix=True, keep={"等級備註"})
        seen = []
        review(ecn, detect_rules(ecn), fake, progress=lambda text, done, total: seen.append((text, done, total)))
        dones = [d for _, d, _ in seen]
        assert dones == sorted(dones)
        assert seen[-1] == ("AI 判斷完成", len(fake.prompts), len(fake.prompts))

    def test_get_client_from_config(self):
        c = get_client()
        assert isinstance(c, OllamaClient)
        assert c.model == "qwen3.5:4b" and c.endpoint == "http://127.0.0.1:11434"

    def test_unsupported_provider_raises(self):
        cfg = get_config()
        cfg["llm"]["provider"] = "other"
        with pytest.raises(LLMUnavailableError):
            get_client(cfg)


# ---------------------------------------------------------------- ① 勾選矩陣

def path(c):
    """上層標籤與欄位標籤（欄位樹上的路徑）。"""
    return "／".join([*(p.label for p in c.parents), c.label])


class TestMatrix:
    """勾選矩陣：欄標題下的空白格是不是同一題的選項，由 AI 判斷。"""

    @pytest.fixture
    def urgent(self):
        return make_doc(make_table([["文件", "急件", "普通件"], ["SOP", "", ""], ["BOM", "", ""]]))

    def test_merge_rows(self, urgent):
        out = detect_fields(urgent, llm_client=_client(matrix=True))
        assert [(c.label, c.type, c.options, c.multiple, c.detected_by) for c in out] == [
            ("SOP", "choice", ["急件", "普通件"], False, "T5"), ("BOM", "choice", ["急件", "普通件"], False, "T5")]
        assert out[0].location.node == "T1/R2/C2" and out[0].parents == []
        assert "AI 合併勾選矩陣：急件＝R2C2、普通件＝R2C3" in out[0].note

    def test_matrix_text_only(self, urgent):
        """勾選矩陣沿用第 2 版問法：只給文字，不附圖。"""
        fake = _client()
        detect_fields(urgent, llm_client=fake, images=lambda cells: b"PNG")
        assert [i for p, i in zip(fake.prompts, fake.images) if p.startswith("表格的一列中")] == [None, None]
        assert matrix_prompt(["需", "不需"]) == legacy_prompts.matrix_prompt(["需", "不需"])

    def test_only_asks_rows_with_two_or_more_cells(self, urgent):
        fake = _client()
        detect_fields(urgent, llm_client=fake)
        asked = [p for p in fake.prompts if p.startswith("表格的一列中")]
        assert asked == [matrix_prompt(["急件", "普通件"])] * 2

    def test_no_merge_when_answer_no(self, urgent):
        out = detect_fields(urgent, llm_client=_client(matrix=False))
        assert [path(c) for c in out] == ["SOP／急件", "SOP／普通件", "BOM／急件", "BOM／普通件"]

    def test_header_containing_separator(self):
        from aieip.core.models import FieldCandidate, Location, Parent
        doc = make_doc(make_table([["項目", "需－A", "需－B"], ["文件", "", ""]]))
        cands = [FieldCandidate(label=h, location=Location(node=f"T1/R2/C{i + 2}"), detected_by="T5",
                                parents=[Parent(label="文件", node="T1/R2/C1")])
                 for i, h in enumerate(["需－A", "需－B"])]
        fake = _client(matrix=True)
        out = review(doc, cands, fake)
        assert fake.prompts == [matrix_prompt(["需－A", "需－B"])]
        assert [(c.label, c.options) for c in out if c.type == "choice"] == [("文件", ["需－A", "需－B"])]


# ---------------------------------------------------------------- ② 低信心候選

class TestLowConfidence:
    def test_yes_enables(self, ecn):
        out = detect_fields(ecn, llm_client=_client(keep={"等級備註"}))
        c = next(c for c in out if c.label == "等級備註")
        assert c.confidence == "high"
        assert "AI 判斷屬於「基本資料」，是欄位（規則不確定），已改為啟用。依據：依據" in c.note
        assert "預設不啟用" not in c.note

    def test_no_stays_disabled_with_note(self, ecn):
        out = detect_fields(ecn, llm_client=_client())
        c = next(c for c in out if c.label == "等級備註")
        assert c.confidence == "low" and "AI 判斷屬於「說明文字」，可能不是欄位。依據：依據" in c.note

    @pytest.mark.parametrize("block,enabled,note", [
        ("基本資料", True, "是欄位"), ("選擇題", True, "是欄位"),
        ("簽核欄", False, "可能不是單獨的欄位"), ("明細表", False, "可能不是單獨的欄位"),
        ("說明文字", False, "可能不是欄位"), ("標題", False, "可能不是欄位"), ("不適用", False, "可能不是欄位")])
    def test_block_mapping(self, ecn, block, enabled, note):
        """基本資料、選擇題 → 啟用；簽核欄、明細表 → 不啟用（多半是簽核格裡的小字、表格裡的一行）；
        說明文字、標題、不適用 → 不是欄位。"""
        out = detect_fields(ecn, llm_client=_client(block_no=block))
        c = next(c for c in out if c.label == "等級備註")
        assert (c.confidence == "high") is enabled and f"屬於「{block}」，{note}" in c.note

    def test_high_confidence_not_asked(self, ecn):
        fake = _client()
        detect_fields(ecn, llm_client=fake)
        keep = [p for p in fake.prompts if BLOCK_Q in p]
        assert len(keep) == 1 and "「等級備註」所在的這一行" in keep[0]


# ---------------------------------------------------------------- ③ 能不能複選

class TestMultiple:
    def test_yes_sets_multiple(self, ecn):
        c = next(c for c in detect_rules(ecn) if c.label == "受文者")
        assert c.type == "choice" and not c.multiple
        out = detect_fields(ecn, llm_client=_client(multiple={"受文者"}))
        c = next(c for c in out if c.label == "受文者")
        assert c.multiple and "AI 判斷可複選，已改為可複選。依據：關係" in c.note

    def test_no_clears_multiple(self, ecn):
        assert next(c for c in detect_rules(ecn) if c.label == "問題I").multiple
        out = detect_fields(ecn, llm_client=_client())
        c = next(c for c in out if c.label == "問題I")
        assert not c.multiple and "AI 判斷不可複選，已改為單選" in c.note

    def test_same_as_rule_no_note(self, ecn):
        out = detect_fields(ecn, llm_client=_client(multiple={"問題I"}))
        by = {c.label: c for c in out}
        assert by["問題I"].multiple and "複選" not in (by["問題I"].note or "")
        assert not by["受文者"].multiple and "單選" not in (by["受文者"].note or "")

    def test_asks_rule_choices_only(self, ecn):
        fake = _client(matrix=True)
        out = detect_fields(ecn, llm_client=fake)
        asked = [p for p in fake.prompts if MULTI_Q in p]
        # 勾選矩陣合併出來的選擇題（T5）本來就只能勾一個，不問
        rule_choices = [prompt_label(c) for c in detect_rules(ecn) if c.type == "choice" and c.detected_by != "T5"]
        assert len(asked) == len(rule_choices) > 0
        assert all(f"「{label}」這一題" in p for label, p in zip(rule_choices, asked))
        # 勾選矩陣合併出來的選擇欄位不問
        assert any(path(c) == "SOP／EL" and c.type == "choice" for c in out)
        assert not any("「SOP－EL」" in p for p in asked)

    def test_missing_options_keeps_rule_result(self, ecn):
        fake = FakeClient(lambda p: {"answer": "no"})         # 沒有理由：格式錯誤，保留規則結果
        out = detect_fields(ecn, llm_client=fake)
        assert next(c for c in out if c.label == "問題I").multiple


# ---------------------------------------------------------------- 型別不問

def test_types_not_asked(ecn):
    fake = _client()
    out = detect_fields(ecn, llm_client=fake)
    assert not any(TYPE_Q in p for p in fake.prompts)
    rule = {(c.label, c.location.node): c.type for c in detect_rules(ecn)}
    assert all(rule.get((c.label, c.location.node), c.type) == c.type for c in out if c.detected_by != "T5")


# ---------------------------------------------------------------- 提示詞（逐字和實驗相同的檢查在 test_llm_flow.py）

class TestPrompts:
    def test_block_prompt_cell(self, ecn):
        c = next(c for c in detect_rules(ecn) if c.label == "等級備註")
        p = block_prompt(ecn, c, {}, False)
        assert p.startswith("表單範本中，「等級備註」所在的這一行屬於表單的哪一種區塊？先在 reason 寫你根據什麼判斷")
        assert "\n要判斷的位置是一格裡的一行，這一行寫著：等級備註：(廠內)" in p
        assert IMAGE_NOTE not in p and IMAGE_NOTE in block_prompt(ecn, c, {}, True)

    def test_prompt_paragraph(self):
        from aieip.core.models import FieldCandidate, Location
        doc = make_doc("前言", "說明：", "請填寫下列資料")
        c = FieldCandidate(label="說明", location=Location(node="P2"), detected_by="I6")
        assert block_prompt(doc, c, {}, False).endswith(
            "\n要判斷的位置是表格外的一段文字：說明：\n上一段：前言；下一段：請填寫下列資料")

    def test_multiple_prompt(self):
        from aieip.core.models import FieldCandidate, Location
        doc = make_doc("受文者：□選項A □選項B", "請勾選")
        c = FieldCandidate(label="受文者", type="choice", options=["選項A", "選項B"], location=Location(node="P1"),
                           detected_by="I2")
        assert multiple_prompt(doc, c, {}, False).startswith(
            "表單範本中，「受文者」這一題的選項有「選項A」「選項B」。先在 purpose 說明這些選項彼此的關係"
            "（是同一件事的不同答案、只會有一個成立，還是可以同時成立的不同項目），"
            "再在 answer 回答：這些選項可以同時勾選多個嗎？（yes 或 no）\n要判斷的位置是表格外的一段文字：")

    def test_label_row(self):
        from aieip.core.models import FieldCandidate, Location
        doc = make_doc(make_table([["承辦人", "主管", "核准"], ["", "", ""]]))
        c = FieldCandidate(label="主管", location=Location(node="T1/R2/C2"), detected_by="T2")
        assert block_prompt(doc, c, {}, False).endswith("標籤所在的那一列，由左到右各格寫著：「承辦人」、「主管」、「核准」")

    def test_diagonal_cell(self):
        from aieip.core.models import FieldCandidate, Location
        doc = make_doc(make_table([["姓名", ""]]))
        c = FieldCandidate(label="姓名", location=Location(node="T1/R1/C2"), detected_by="T1")
        from aieip.core.llm.context import SLASH
        assert f"\n{SLASH}\n" in block_prompt(doc, c, {0: {(0, 1)}}, False)
        assert SLASH not in block_prompt(doc, c, {}, False)


# ---------------------------------------------------------------- 附圖

class TestImages:
    def test_image_attached_with_note(self, ecn):
        fake = _client(keep={"等級備註"})
        detect_fields(ecn, llm_client=fake, images=lambda cells: b"PNG")
        asked = [(p, i) for p, i in zip(fake.prompts, fake.images) if not p.startswith("表格的一列中")]
        assert asked and all(IMAGE_NOTE in p and i == b"PNG" for p, i in asked)

    def test_no_image_no_note(self, ecn):
        fake = _client()
        detect_fields(ecn, llm_client=fake, images=lambda cells: None)
        assert fake.prompts and not any(IMAGE_NOTE in p for p in fake.prompts)
        assert set(fake.images) == {None}

    def test_without_source_text_only(self, ecn):
        fake = _client()
        detect_fields(ecn, llm_client=fake)
        assert set(fake.images) == {None}


# ---------------------------------------------------------------- OllamaClient（以 monkeypatch 取代網路）

class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestOllamaClient:
    def _patch(self, monkeypatch, content=None, error=None):
        calls = []

        def fake_urlopen(req, timeout):
            calls.append(json.loads(req.data))
            if error:
                raise error
            return _Resp(json.dumps({"message": {"content": content}}).encode())
        monkeypatch.setattr(client_mod.urllib.request, "urlopen", fake_urlopen)
        return calls

    def test_request_and_parse(self, monkeypatch):
        calls = self._patch(monkeypatch, content='{"answer": "yes"}')
        c = OllamaClient("http://127.0.0.1:11434/", "qwen3.5:4b")
        assert c.ask("問題", YES_NO) == {"answer": "yes"}
        body = calls[0]
        assert body["model"] == "qwen3.5:4b" and body["think"] is False and body["format"] == YES_NO
        assert body["options"]["temperature"] == 0 and body["options"]["seed"] == 0
        assert body["options"]["num_predict"] == 1024
        assert c.ask("問題", YES_NO) == {"answer": "yes"} and len(calls) == 1    # 同一題不重問
        assert [m["role"] for m in body["messages"]] == ["user"]

    def test_system_message(self, monkeypatch):
        calls = self._patch(monkeypatch, content='{"answer": "yes"}')
        c = OllamaClient("http://x", "m")
        c.ask("問題", YES_NO, system="系統")
        assert calls[0]["messages"] == [{"role": "system", "content": "系統"}, {"role": "user", "content": "問題"}]
        c.ask("問題", YES_NO)                     # 系統訊息不同 → 不共用快取
        assert len(calls) == 2

    def test_image(self, monkeypatch):
        calls = self._patch(monkeypatch, content='{"answer": "yes"}')
        c = OllamaClient("http://x", "m")
        c.ask("問題", YES_NO, image=b"PNG")
        assert calls[0]["messages"] == [{"role": "user", "content": "問題", "images": ["UE5H"]}]
        c.ask("問題", YES_NO)                     # 沒有附圖 → 不共用快取
        assert len(calls) == 2 and "images" not in calls[1]["messages"][0]

    def test_bad_answer_returns_none(self, monkeypatch):
        self._patch(monkeypatch, content='{"answer": "maybe"}')
        assert OllamaClient("http://x", "m").ask("問題", YES_NO) is None

    def test_connection_error_raises(self, monkeypatch):
        self._patch(monkeypatch, error=urllib.error.URLError("refused"))
        with pytest.raises(LLMUnavailableError, match="連不上 AI 模型"):
            OllamaClient("http://x", "m").ask("一", YES_NO)

    def test_timeout_raises(self, monkeypatch):
        self._patch(monkeypatch, error=TimeoutError("timed out"))
        with pytest.raises(LLMUnavailableError):
            OllamaClient("http://x", "m").ask("一", YES_NO)

    def test_model_missing_raises(self, monkeypatch):
        err = urllib.error.HTTPError("http://x/api/chat", 404, "Not Found", {},
                                     io.BytesIO(b'{"error":"model not found"}'))
        self._patch(monkeypatch, error=err)
        with pytest.raises(LLMUnavailableError, match="HTTP 404"):
            OllamaClient("http://x", "m").ask("一", YES_NO)


# ---------------------------------------------------------------- 整合測試（需要本機 Ollama；連不上時失敗）

@pytest.mark.llm
def test_goldens_with_llm():
    from aieip.tools.evaluate import diff, evaluate_rules, evaluate_with_llm, find_goldens
    client = get_client()
    n_gold = n_pred = matched = broken = extra = 0
    for g in find_goldens():
        rules = evaluate_rules(g)
        res = evaluate_with_llm(g, client)
        d = diff(rules, res)
        broken += len(d.broken); extra += len(d.new_extra)
        n_gold += res.enabled.n_gold; n_pred += res.enabled.n_pred; matched += res.enabled.matched
    # 不設門檻：只確認能跑完，並印出分數（pytest -m llm -s 可看到）
    print(f"precision {matched / n_pred:.1%}、recall {matched / n_gold:.1%}、改錯 {broken}、多抓 {extra}")
