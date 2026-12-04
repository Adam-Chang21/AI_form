"""審核頁面共用：規則編輯器的欄位 ↔ 規則、取到的值 ↔ 核對表格中的文字。不依賴 Streamlit，方便測試。"""
from __future__ import annotations

import json
import re
from typing import Any

from pydantic import ValidationError

from aieip.core.audit.draft import CHECK_INFO
from aieip.core.audit.models import FieldValue, FormTemplate, Rule
from aieip.core.audit.program import PLACEHOLDERS
from aieip.core.audit.validate import check_rule, rule_field_ids

EXEC_ZH = {"program": "程式檢查", "ai": "AI 判斷", "ai_facts": "AI 事實抽取"}
EXEC_HELP = {
    "program": "結果確定，可以判「必須補」。例如必填、數值範圍、格式、只能填某些值。",
    "ai": "問 AI 一個是／否問題（答「是」代表符合規則），例如「變更說明有沒有寫出具體原因」。AI 判不通過一律是「建議補」。",
    "ai_facts": "AI 只回答幾個「原文有沒有明確寫到」的事實，程式依對照表推出值，再和表單比對。結構較複雜，用 JSON 填。",
}
TYPE_ZH = {"text": "文字", "choice": "單選", "multi_choice": "複選", "checkbox": "核取", "number": "數字",
           "date": "日期", "table": "明細表"}
SEV_ZH = {"must": "必須補", "suggest": "建議補"}
CHECKED_WORDS = {"已勾選", "是", "v", "✓", "✔", "☑", "☒", "■", "x", "true", "yes", "y"}

FACTS_EXAMPLE = {
    "facts": [{"id": "f1", "question": "原文有沒有明確寫到……？"}],
    "derive": [{"when": {"f1": "yes"}, "value": "A"}, {"when": {"f1": "no"}, "value": "B"}],
    "compare": {"kind": "marked_equal", "fields": ["f01"], "params": {}},
    "on_unsure": "ask_human",
    "unsure_message": "",
}


def split_list(text: str) -> list[str]:
    return [x.strip() for x in re.split(r"[、,，\n]", text or "") if x.strip()]


def _num_text(x: Any) -> str:
    return "" if x is None else f"{x:g}" if isinstance(x, (int, float)) else str(x)


# ================================================================ 規則 ↔ 編輯器

def rule_to_state(rule: dict) -> dict[str, Any]:
    """規則（dict）→ 編輯器各欄位的值（session_state 的 re_ 開頭的鍵）。"""
    check = rule.get("check") or {}
    kind = check.get("kind", "required")
    p = check.get("params") or {}
    facts = {k: rule.get(k) for k in ("facts", "derive", "compare", "on_unsure", "unsure_message")}
    if not rule.get("facts"):
        facts = FACTS_EXAMPLE
    return {
        "re_id": rule.get("id", ""), "re_text": rule.get("text", ""),
        "re_exec": rule.get("executor", "program"), "re_fields": list(rule.get("fields", [])),
        "re_kind": kind if kind in CHECK_INFO else "required",
        "re_words": "、".join(p.get("words", PLACEHOLDERS)), "re_allowed": "、".join(map(str, p.get("allowed", []))),
        "re_min": _num_text(p.get("min")), "re_max": _num_text(p.get("max")),
        "re_percent": bool(p.get("percent", False)), "re_tol": _num_text(p.get("tolerance")),
        "re_equals": str(p.get("equals", "")), "re_pattern": p.get("pattern", ""),
        "re_lookup": json.dumps(p if kind == "lookup_match" else
                                {"table": "", "key_field": "", "key_column": "", "match": {}},
                                ensure_ascii=False, indent=1),
        "re_question": rule.get("question") or "",
        "re_good": "\n".join(rule.get("good_examples", [])), "re_bad": "\n".join(rule.get("bad_examples", [])),
        "re_facts": json.dumps(facts, ensure_ascii=False, indent=1),
        "re_sev": rule.get("severity") or "suggest",          # rule 為 model_dump(mode="json")，嚴重度是字串
        "re_msg": rule.get("message", ""), "re_source": rule.get("source", ""),
        "re_enabled": rule.get("enabled", True),
    }


def _params(st: dict) -> tuple[dict, list[str]]:
    kind, errs, p = st["re_kind"], [], {}
    if kind == "not_placeholder":
        words = split_list(st["re_words"])
        if words and words != list(PLACEHOLDERS):        # 和預設相同就不寫（規則檔維持原樣）
            p["words"] = words
    elif kind == "in_list":
        p["allowed"] = split_list(st["re_allowed"])
    elif kind == "number_range":
        for k in ("min", "max"):
            v = st[f"re_{k}"].strip()
            if v:
                try:
                    p[k] = float(v.replace(",", ""))
                except ValueError:
                    errs.append(f"{'下限' if k == 'min' else '上限'}「{v}」不是數字")
    elif kind == "product_equals":
        if st["re_percent"]:
            p["percent"] = True
        if st["re_tol"].strip():
            try:
                p["tolerance"] = float(st["re_tol"])
            except ValueError:
                errs.append(f"容許誤差「{st['re_tol']}」不是數字")
    elif kind == "required_if":
        if st["re_equals"].strip():
            p["equals"] = st["re_equals"].strip()
    elif kind == "regex":
        p["pattern"] = st["re_pattern"]
    elif kind == "lookup_match":
        try:
            p = json.loads(st["re_lookup"] or "{}")
            if not isinstance(p, dict):
                raise ValueError("要是 JSON 物件")
        except ValueError as e:
            errs.append(f"資料庫比對的參數不是正確的 JSON：{e}")
            p = {}
    return p, errs


def state_to_rule(st: dict, form_type: str, template: FormTemplate) -> tuple[Rule | None, list[str]]:
    """編輯器各欄位 → Rule；回傳（規則, 問題清單）。有問題時規則為 None（不能儲存）。"""
    errs: list[str] = []
    rid = st["re_id"].strip()
    if not rid:
        errs.append("請填規則代號")
    if not st["re_text"].strip():
        errs.append("請填規則原文")
    if not st["re_fields"]:
        errs.append("請選至少一個欄位")
    data: dict[str, Any] = {
        "id": rid, "form_type": form_type, "fields": st["re_fields"], "text": st["re_text"].strip(),
        "executor": st["re_exec"], "message": st["re_msg"].strip(), "source": st["re_source"].strip(),
        "enabled": st["re_enabled"],
        "severity": st["re_sev"] if st["re_exec"] == "program" else "suggest",
    }
    if st["re_exec"] == "program":
        params, perr = _params(st)
        errs += perr
        data["check"] = {"kind": st["re_kind"], "params": params}
    elif st["re_exec"] == "ai":
        data["question"] = st["re_question"].strip()
        data["good_examples"] = [x.strip() for x in st["re_good"].splitlines() if x.strip()]
        data["bad_examples"] = [x.strip() for x in st["re_bad"].splitlines() if x.strip()]
        if not data["question"]:
            errs.append("請填要問 AI 的問題")
    else:
        try:
            extra = json.loads(st["re_facts"] or "{}")
            if not isinstance(extra, dict):
                raise ValueError("要是 JSON 物件")
            data.update({k: v for k, v in extra.items()
                         if k in ("facts", "derive", "compare", "on_unsure", "unsure_message")})
        except ValueError as e:
            errs.append(f"事實抽取的設定不是正確的 JSON：{e}")
    if errs:
        return None, errs
    try:
        rule = Rule.model_validate(data)
    except ValidationError as e:
        return None, [f"{'.'.join(map(str, x['loc'])) or '規則'}：{x['msg']}" for x in e.errors()]
    errs = check_rule(rule, template.ids())
    return (None, errs) if errs else (rule, [])


def table_warnings(rule: Rule, template: FormTemplate) -> list[str]:
    """明細表是整張表：程式檢查只能判斷有沒有填。"""
    if rule.executor != "program" or rule.check.kind in ("required", "at_least_one", "required_if"):
        return []
    types = {f.id: f.type for f in template.fields}
    tables = [f for f in rule_field_ids(rule) if types.get(f) == "table"]
    if not tables:
        return []
    return [f"「{'、'.join(tables)}」是明細表（整張表一個值），「{CHECK_INFO[rule.check.kind][0]}」看不了表裡的內容，"
            "審核時會變成「請人確認」。要檢查表內的數字或文字，請改用 AI 判斷。"]


# ================================================================ 取到的值 ↔ 核對表格

def value_to_text(f: FieldValue) -> str:
    v = f.value
    if v is None:
        return ""
    if f.type == "checkbox":
        return "已勾選" if v else ""
    if isinstance(v, list):
        return "、".join(map(str, v))
    return str(v)


def text_to_value(f: FieldValue, text: str) -> FieldValue:
    """核對表格中改過的文字 → 欄位值（明細表另外處理）。"""
    t = text.strip() if isinstance(text, str) else ""          # 清空的格子是 None 或 NaN
    if f.type == "checkbox":
        v: Any = True if t.lower() in CHECKED_WORDS else None
        return f.model_copy(update={"value": v, "raw_text": "已勾選" if v else "未勾選"})
    if not t:
        return f.model_copy(update={"value": None, "raw_text": ""})
    if f.type == "multi_choice" or (f.type == "choice" and "、" in t):
        return f.model_copy(update={"value": split_list(t), "raw_text": ""})
    return f.model_copy(update={"value": t, "raw_text": ""})
