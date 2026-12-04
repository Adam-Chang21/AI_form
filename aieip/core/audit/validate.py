"""檢查規則檔本身有沒有寫錯。規則是對話產生的，交給審核前先跑這裡。

抓的錯：欄位 ID 對不上欄位定義檔、檢查類型不存在、必要參數沒給、regex 寫錯、
derive 用到沒定義的事實、規則 ID 重複、表單類型不一致。
"""
from __future__ import annotations

import re

from .models import FormTemplate, Rule, RuleSet
from .facts import COMPARES
from .program import CHECKS

# 每種程式檢查一定要有的參數
REQUIRED_PARAMS: dict[str, list[str]] = {
    "in_list": ["allowed"],
    "regex": ["pattern"],
    "lookup_match": ["table", "key_field", "key_column"],
}
# 每種檢查至少要幾個欄位
MIN_FIELDS: dict[str, int] = {"product_equals": 3, "required_if": 2}


def rule_field_ids(rule: Rule) -> list[str]:
    """這條規則用到的所有欄位 ID（含參數和比對裡的）。"""
    ids = list(rule.fields)
    if rule.check is not None:
        p = rule.check.params
        ids += [p[k] for k in ("key_field", "when_field") if p.get(k)]
        ids += list(p.get("match", {}).keys())
    if rule.compare is not None:
        ids += rule.compare.fields
    return list(dict.fromkeys(ids))


def check_rule(rule: Rule, field_ids: set[str] | None = None) -> list[str]:
    errs = []
    if field_ids is not None:
        missing = [f for f in rule_field_ids(rule) if f not in field_ids]
        if missing:
            errs.append(f"用到不存在的欄位 ID：{'、'.join(missing)}")
    if rule.executor == "program":
        kind, params = rule.check.kind, rule.check.params
        if kind not in CHECKS:
            errs.append(f"不認識的檢查類型 {kind}（可用：{'、'.join(CHECKS)}）")
        for k in REQUIRED_PARAMS.get(kind, []):
            if k not in params:
                errs.append(f"{kind} 缺少參數 {k}")
        if len(rule.fields) < MIN_FIELDS.get(kind, 1):
            errs.append(f"{kind} 至少要 {MIN_FIELDS[kind]} 個欄位")
        if kind == "number_range" and params.get("min") is None and params.get("max") is None:
            errs.append("number_range 至少要給 min 或 max")
        if kind == "regex" and "pattern" in params:
            try:
                re.compile(params["pattern"])
            except re.error as e:
                errs.append(f"regex 寫錯：{e}")
    if rule.executor == "ai_facts":
        fact_ids = {f.id for f in rule.facts}
        for i, row in enumerate(rule.derive):
            bad = [k for k in row.when if k not in fact_ids]
            if bad:
                errs.append(f"derive 第 {i + 1} 列用到沒定義的事實：{'、'.join(bad)}")
        if rule.compare.kind not in COMPARES:
            errs.append(f"不認識的比對方式 {rule.compare.kind}（可用：{'、'.join(COMPARES)}）")
        if rule.compare.kind == "multiply_equals" and len(rule.compare.fields) < 2:
            errs.append("multiply_equals 要 2 個欄位")
    return errs


def validate_ruleset(ruleset: RuleSet, template: FormTemplate | None = None) -> list[str]:
    """回傳問題清單；空清單代表沒問題。"""
    problems = []
    if template is not None and template.form_type != ruleset.form_type:
        problems.append(f"規則檔是 {ruleset.form_type}，欄位定義檔是 {template.form_type}")
    seen = set()
    for r in ruleset.rules:
        if r.id in seen:
            problems.append(f"{r.id}：規則 ID 重複")
        seen.add(r.id)
        if r.form_type != ruleset.form_type:
            problems.append(f"{r.id}：表單類型 {r.form_type} 和規則檔 {ruleset.form_type} 不同")
        problems += [f"{r.id}：{e}" for e in check_rule(r, template.ids() if template else None)]
    return problems
