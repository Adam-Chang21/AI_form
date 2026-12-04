"""AI 起草審核規則：使用者用一句話描述規則，AI 選執行方式、欄位、檢查類型，填成規則草稿；使用者在編輯器核對後才儲存。

- 欄位只能從表單的欄位編號中選（JSON Schema 的 enum），不會編出不存在的欄位。
- 只起草程式檢查與 AI 判斷兩種；AI 事實抽取（ai_facts）結構複雜，由使用者在編輯器手動建立。
- 「和資料庫比對」（lookup_match）需要資料表名稱，AI 不知道，不讓 AI 選。
- 草稿用 check_rule 檢查，問題列給使用者看；AI 只是起草，存不存由使用者決定。
"""
from __future__ import annotations

from typing import Any

from ..llm.client import LLMClient
from .models import FormTemplate, ProgramCheck, Rule, Severity
from .program import PLACEHOLDERS
from .validate import check_rule

PROMPT_VERSION = "draft-rule-0.2"

# 程式檢查的中文名稱與說明（編輯器與起草提示詞共用）
CHECK_INFO: dict[str, tuple[str, str]] = {
    "required": ("必填", "選的欄位每個都要填"),
    "at_least_one": ("至少填一個", "選的欄位中至少一個有填"),
    "not_placeholder": ("不能只寫「無」", "不能只寫「無」「N/A」「同上」這類字（空白不算，空白交給必填）"),
    "in_list": ("只能填指定的值", "值要在允許清單中（allowed）"),
    "number_range": ("數值範圍", "數值要在 min～max 之間（可只給一邊）"),
    "product_equals": ("相乘要相等", "第 1 個欄位 × 第 2 個欄位 ＝ 第 3 個欄位（percent：第 1 個是百分比）"),
    "required_if": ("某欄有填時其他欄要填", "第 1 個欄位有填（或等於 equals）時，其餘欄位要填"),
    "regex": ("格式", "值要完全符合正規表示式（pattern）"),
    "lookup_match": ("和資料庫比對", "到資料庫的表找一筆，比對欄位是否一致（參數用 JSON 填）"),
}
DRAFT_CHECKS = [k for k in CHECK_INFO if k != "lookup_match"]

SYSTEM = """你是企業表單審核規則的設計助理。使用者會用一句話描述一條審核規則，你要把它整理成結構化的規則草稿。
執行方式（executor）二選一：
- program：可以用程式確定判斷的規則（必填、數值範圍、格式、只能填某些值、相乘相等…），選一種 check_kind。
- ai：需要理解文字內容才能判斷的規則（例如「原因要寫具體」「說明要提到影響範圍」），寫一個 question：
  答「是」代表符合規則，問題只問一件事。
fields 只能從欄位清單中選，選規則實際用到的欄位。
severity：program 規則中，沒填或填錯就不能送出的用 must，其他用 suggest；ai 規則一律 suggest。
message 是不通過時給申請人看的一句提示（繁體中文）。
參數（只填這種檢查用得到的，用不到的填空字串或空清單）：
- allowed：in_list 允許的值清單。
- min、max：number_range 的下限、上限（阿拉伯數字，例如「不能是負數」→ min 填 0）。
- pattern：regex 的正規表示式。
- equals：required_if 的條件值（例如「問題F選『是』時…」→ fields 第 1 個是問題F，equals 填 是）。
- percent：product_equals 的第 1 個欄位是百分比時填 true。
只輸出 JSON。"""


def _schema(template: FormTemplate) -> dict:
    names = [f.id for f in template.fields]
    s = {"type": "string"}
    return {
        "type": "object",
        "properties": {
            "executor": {"type": "string", "enum": ["program", "ai"]},
            "fields": {"type": "array", "items": {"type": "string", "enum": names}, "minItems": 1},
            "check_kind": {"type": "string", "enum": DRAFT_CHECKS + [""]},
            "allowed": {"type": "array", "items": s},
            "min": s, "max": s, "pattern": s, "equals": s,
            "percent": {"type": "boolean"},
            "question": s,
            "severity": {"type": "string", "enum": ["must", "suggest"]},
            "message": s,
        },
        "required": ["executor", "fields", "check_kind", "allowed", "min", "max", "pattern", "equals",
                     "percent", "question", "severity", "message"],
    }


def _field_lines(template: FormTemplate) -> str:
    out = []
    for f in template.fields:
        extra = ""
        if f.options:
            extra = f"，選項：{'、'.join(f.options)}"
        elif f.columns:
            extra = f"，欄：{'、'.join(f.columns)}"
        label = f"：{f.label}" if f.label and f.label != f.id else ""
        out.append(f"- {f.id}{label}（{f.type}{extra}）")
    return "\n".join(out)


def draft_prompt(text: str, template: FormTemplate) -> str:
    checks = "\n".join(f"- {k}：{CHECK_INFO[k][0]}，{CHECK_INFO[k][1]}" for k in DRAFT_CHECKS)
    return (f"表單：{template.form_type}\n欄位清單（欄位編號：欄位（型別）；fields 填欄位編號）：\n{_field_lines(template)}\n\n"
            f"程式檢查類型（check_kind）：\n{checks}\n\n規則：{text}")


def _num(x: str) -> float | None:
    try:
        return float(str(x).replace(",", "").strip())
    except ValueError:
        return None


def rule_from_draft(out: dict, text: str, rule_id: str, template: FormTemplate) -> Rule:
    """AI 的回答 → Rule（參數只留這種檢查用得到的）。"""
    fields = list(dict.fromkeys(f for f in out.get("fields", []) if f in template.ids()))
    if out.get("executor") == "ai":
        return Rule(id=rule_id, form_type=template.form_type, fields=fields or [template.fields[0].id], text=text,
                    executor="ai", question=(out.get("question") or text).strip(),
                    severity=Severity.SUGGEST, message=out.get("message", "").strip())
    kind = out.get("check_kind") or "required"
    params: dict[str, Any] = {}
    if kind == "in_list":
        params["allowed"] = [a for a in out.get("allowed", []) if str(a).strip()]
    elif kind == "number_range":
        for k in ("min", "max"):
            v = _num(out.get(k, ""))
            if v is not None:
                params[k] = v
    elif kind == "regex":
        params["pattern"] = out.get("pattern", "")
    elif kind == "required_if" and str(out.get("equals", "")).strip():
        params["equals"] = out["equals"].strip()
    elif kind == "product_equals" and out.get("percent"):
        params["percent"] = True
    elif kind == "not_placeholder":
        params["words"] = list(PLACEHOLDERS)
    sev = Severity.MUST if out.get("severity") == "must" else Severity.SUGGEST
    return Rule(id=rule_id, form_type=template.form_type, fields=fields or [template.fields[0].id], text=text,
                executor="program", check=ProgramCheck(kind=kind, params=params), severity=sev,
                message=out.get("message", "").strip())


def draft_rule(text: str, template: FormTemplate, client: LLMClient, rule_id: str) -> tuple[Rule | None, list[str]]:
    """回傳（規則草稿, 問題清單）。模型回答格式錯誤回傳 (None, [原因])；連不上模型拋出 LLMUnavailableError。"""
    if not template.fields:
        return None, ["這個表單種類沒有欄位"]
    out = client.ask(draft_prompt(text, template), _schema(template), system=SYSTEM)
    if not isinstance(out, dict):
        return None, ["AI 回答的格式不對，請改寫規則描述再試一次，或手動建立"]
    rule = rule_from_draft(out, text, rule_id, template)
    return rule, check_rule(rule, template.ids())


def next_rule_id(existing: list[str]) -> str:
    n = 1
    while f"R{n:03d}" in existing:
        n += 1
    return f"R{n:03d}"
