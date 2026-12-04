"""審核階段：依規則檢查一份填好的表單（移植自 form-review，設計見 docs/audit.md）。

audit_form(form, ruleset, client) -> ReviewResult：先跑程式規則，再逐條問 AI。
規則三種執行方式：program（程式檢查）、ai（AI 回答是／否並引用原文）、
ai_facts（AI 只回答事實，程式查表推出值再和表單比對）。

和建立階段的差別：建立階段 AI 是必要流程，連不上模型就報錯；
審核階段連不上模型時程式規則照常出結果，AI 規則標「AI 未完成」，交給人看。
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from ..config import section
from ..llm.client import LLMClient, LLMUnavailableError, OllamaClient
from . import ai, facts
from .ai import run_ai_rule
from .facts import run_facts_rule
from .models import (SEVERITY_ZH, STATUS_ZH, FilledForm, FormTemplate, ReviewResult, Rule, RuleResult,
                     RuleSet, Severity, Status, template_from_schema)
from .program import run_program_rule
from .validate import rule_field_ids, validate_ruleset

__all__ = ["audit_form", "get_client", "load_db", "load_ruleset", "load_template", "validate_ruleset",
           "template_from_schema", "FilledForm", "FormTemplate", "ReviewResult", "Rule", "RuleResult",
           "RuleSet", "Severity", "Status", "SEVERITY_ZH", "STATUS_ZH"]


def load_ruleset(path: str | Path) -> RuleSet:
    return RuleSet.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


def load_template(path: str | Path) -> FormTemplate:
    return FormTemplate.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


def load_db(folder: str | Path) -> dict[str, list[dict]]:
    """讀合成資料庫（每個 .json 檔是一張表，例如 orders.json）。之後換成 SQLite／ERP。"""
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in Path(folder).glob("*.json")}


def get_client(cfg: dict | None = None, model: str | None = None) -> OllamaClient:
    """審核用的模型：沿用 [llm] 的設定，[audit] 的同名設定優先（審核的輸入含欄位全文，num_ctx 要比較大）。"""
    c = {**section("llm", cfg), **section("audit", cfg)}
    if c.get("provider", "ollama") != "ollama":
        raise LLMUnavailableError(f"不支援的 llm.provider：{c.get('provider')}")
    return OllamaClient(c.get("endpoint", "http://127.0.0.1:11434"), model or c.get("model", "qwen3.5:4b"),
                        timeout_s=c.get("timeout_s", 60), num_ctx=c.get("num_ctx", 4096),
                        num_predict=c.get("num_predict", 1024))


def audit_form(form: FilledForm, ruleset: RuleSet, client: LLMClient | None = None,
               errors: list[str] | None = None, db: dict | None = None) -> ReviewResult:
    """先跑所有程式規則，再逐條問 AI。沒有 client 就只跑程式規則（AI 規則標「AI 未完成」）。"""
    if form.form_type != ruleset.form_type:
        raise ValueError(f"表單類型 {form.form_type} 和規則 {ruleset.form_type} 不同")
    t0 = time.monotonic()
    have = {f.id for f in form.fields}
    rules, results = [], []
    for r in ruleset.rules:
        if not r.enabled:
            continue
        missing = [fid for fid in rule_field_ids(r) if fid not in have]
        if missing:
            # 欄位 ID 對不上（多半是打錯）：明確報錯，不要默默略過或通過
            results.append(RuleResult(rule_id=r.id, executor=r.executor, status=Status.RULE_ERROR,
                                      reason=f"表單裡沒有欄位 {'、'.join(missing)}，請檢查規則的欄位 ID"))
        else:
            rules.append(r)
    results += [run_program_rule(r, form, db or {}) for r in rules if r.executor == "program"]
    down = None if client is not None else "沒有連接模型"   # 連不上模型後，剩下的 AI 規則不再呼叫（每次都要等逾時）
    for r in rules:
        if r.executor == "program":
            continue
        if down is None:
            try:
                run = run_ai_rule if r.executor == "ai" else run_facts_rule
                results.append(run(r, form, client, errors))
                continue
            except LLMUnavailableError as e:
                down = str(e)
                if errors is not None:
                    errors.append(f"{r.id}: {down}")
        results.append(RuleResult(rule_id=r.id, executor=r.executor, status=Status.AI_FAILED, reason=down))
    return ReviewResult(doc_id=form.doc_id, form_type=form.form_type,
                        model=getattr(client, "model", "") if client is not None else "",
                        ruleset_version=ruleset.version,
                        prompt_versions={"ai": ai.PROMPT_VERSION, "ai_facts": facts.PROMPT_VERSION},
                        reviewed_at=datetime.now().isoformat(timespec="seconds"), results=results,
                        total_ms=int((time.monotonic() - t0) * 1000))
