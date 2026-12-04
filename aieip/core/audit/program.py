"""程式規則：結果確定、可以判「必須補」。

每種檢查是一個函式 (rule, form, db) -> (通過?, 證據)；db 是資料庫的表（查訂單、查事前單用）。
「通過?」是 True／False，或 None（看不出來，例如金額欄寫的不是數字）→ 請人確認。
要新增檢查類型，在 CHECKS 加一個，並在 validate.py 的 REQUIRED_PARAMS 寫它需要的參數。
"""
from __future__ import annotations

import re
from typing import Callable

from .numbers import to_number
from .models import FilledForm, Rule, RuleResult, Status

CheckFn = Callable[..., tuple[bool | None, str]]
PLACEHOLDERS = ["無", "N/A", "NA", "-", "—", "略", "同上", "none"]


def _values(rule: Rule, form: FilledForm):
    return [form.field(fid) for fid in rule.fields]


def _name(form: FilledForm, fid: str) -> str:
    """證據給主管看：用表單上的欄位名稱，不用內部編號。"""
    f = form.field(fid)
    return (f.label if f is not None and f.label else fid)


def _names(form: FilledForm, fids) -> str:
    return "、".join(f"「{_name(form, x)}」" for x in fids)


def required(rule, form, db=None):
    """每個欄位都要填。"""
    missing = [fid for fid, f in zip(rule.fields, _values(rule, form)) if f is None or f.is_empty()]
    return (not missing, f"{_names(form, missing)}沒有填。" if missing else "")


def at_least_one(rule, form, db=None):
    """欄位中至少一個有填（例如五類等級至少標一類）。"""
    ok = any(f is not None and not f.is_empty() for f in _values(rule, form))
    return ok, "" if ok else f"{_names(form, rule.fields)}都沒有填。"


def not_placeholder(rule, form, db=None):
    """不能只寫「無」「N/A」這類字。空白不算（交給 required）。"""
    words = [w.lower() for w in rule.check.params.get("words", PLACEHOLDERS)]
    for fid, f in zip(rule.fields, _values(rule, form)):
        if f is not None and not f.is_empty() and f.text().strip().strip("。.").lower() in words:
            return False, f"「{_name(form, fid)}」只寫了「{f.text().strip()}」，沒有實際內容。"
    return True, ""


def in_list(rule, form, db=None):
    """值要在允許清單裡。params: allowed"""
    allowed = rule.check.params["allowed"]
    for fid, f in zip(rule.fields, _values(rule, form)):
        if f is None or f.is_empty():
            continue
        vals = f.value if isinstance(f.value, list) else [f.value]
        bad = [v for v in vals if v not in allowed]
        if bad:
            return False, (f"「{_name(form, fid)}」填了「{'、'.join(map(str, bad))}」，"
                           f"只能填{'、'.join(map(str, allowed))}。")
    return True, ""


def number_range(rule, form, db=None):
    """數值範圍。params: min, max（可只給一個）"""
    lo, hi = rule.check.params.get("min"), rule.check.params.get("max")
    for fid, f in zip(rule.fields, _values(rule, form)):
        if f is None or f.is_empty():
            continue
        try:
            x = to_number(f.value)
        except ValueError:
            return None, f"「{_name(form, fid)}」填的「{f.value}」看不出是數字。"
        if (lo is not None and x < lo) or (hi is not None and x > hi):
            rng = (f"{lo:g}～{hi:g} 之間" if lo is not None and hi is not None
                   else f"至少 {lo:g}" if lo is not None else f"最多 {hi:g}")
            return False, f"「{_name(form, fid)}」填 {x:g}，應該是{rng}。"
    return True, ""


def product_equals(rule, form, db=None):
    """fields[0] × fields[1] = fields[2]（例如佣金% × 價格 = 金額）。params: tolerance（預設 0.5）"""
    fs = _values(rule, form)
    if any(f is None or f.is_empty() for f in fs[:3]):
        return True, ""  # 有空白交給 required
    nums = []
    for f in fs[:3]:
        try:
            nums.append(to_number(f.value))
        except ValueError:
            return None, f"「{f.label or f.id}」填的「{f.value}」看不出是數字。"
    a, b, c = nums
    if rule.check.params.get("percent"):
        a /= 100
    tol = rule.check.params.get("tolerance", 0.5)
    ok = abs(a * b - c) <= tol
    n = lambda x: f"{x:,.0f}" if abs(x) >= 1 else f"{x:g}"
    return ok, "" if ok else (f"{n(a) if a >= 1 else f'{a:.2%}'} × {n(b)} 應該是 {n(a * b)}，"
                              f"但「{fs[2].label or fs[2].id}」填 {n(c)}。")


def required_if(rule, form, db=None):
    """fields[0] 有填（或等於 params.equals）時，其餘欄位要填。"""
    cond, *others = _values(rule, form)
    if cond is None or cond.is_empty():
        return True, ""
    eq = rule.check.params.get("equals")
    if eq is not None and cond.value != eq:
        return True, ""
    missing = [fid for fid, f in zip(rule.fields[1:], others) if f is None or f.is_empty()]
    return (not missing, f"「{cond.label or rule.fields[0]}」有填，但{_names(form, missing)}沒有填。"
            if missing else "")


def regex(rule, form, db=None):
    """格式符合正規表示式。params: pattern"""
    pat = re.compile(rule.check.params["pattern"])
    for fid, f in zip(rule.fields, _values(rule, form)):
        if f is not None and not f.is_empty() and not pat.fullmatch(f.text().strip()):
            return False, f"「{_name(form, fid)}」填「{f.text().strip()}」，格式不對。"
    return True, ""


def _same(a, b, tol: float) -> bool:
    try:
        return abs(to_number(a) - to_number(b)) <= tol
    except ValueError:
        return str(a).strip() == str(b).strip()


def lookup_match(rule, form, db=None):
    """到資料庫的表找一筆，比對欄位是否一致（例如客戶、機台價格要和訂單一致；事後單要有對應的事前單）。
    params: table, key_field（表單欄位）, key_column（表的欄位）, match {表單欄位: 表的欄位},
            when_field / when_equals（選填，條件成立才檢查）, tolerance（數字容許誤差，預設 0.5）
    key 欄位空白時不檢查（交給 required / required_if）。"""
    p = rule.check.params
    if p.get("when_field"):
        w = form.field(p["when_field"])
        if w is None or w.value != p.get("when_equals"):
            return True, ""
    key = form.field(p["key_field"])
    if key is None or key.is_empty():
        return True, ""
    rows = (db or {}).get(p["table"])
    if rows is None:
        raise KeyError(f"資料庫沒有 {p['table']} 這張表")  # 設定問題，不是申請人填錯
    row = next((r for r in rows if str(r.get(p["key_column"])) == str(key.value).strip()), None)
    if row is None:
        return False, f"{p['table']} 找不到 {key.label or key.id}＝{key.value}"
    tol = p.get("tolerance", 0.5)
    diff = []
    for fid, col in p.get("match", {}).items():
        f = form.field(fid)
        if f is not None and not f.is_empty() and not _same(f.value, row.get(col), tol):
            diff.append(f"{f.label or fid} 填「{f.value}」，{p['table']} 是「{row.get(col)}」")
    return (not diff, "；".join(diff))


CHECKS: dict[str, CheckFn] = {
    "required": required, "at_least_one": at_least_one, "not_placeholder": not_placeholder,
    "in_list": in_list, "number_range": number_range, "product_equals": product_equals,
    "required_if": required_if, "regex": regex, "lookup_match": lookup_match,
}


def run_program_rule(rule: Rule, form: FilledForm, db: dict | None = None) -> RuleResult:
    fn = CHECKS.get(rule.check.kind)
    if fn is None:
        return RuleResult(rule_id=rule.id, executor="program", status=Status.RULE_ERROR,
                          reason=f"不認識的檢查類型 {rule.check.kind}")
    try:
        ok, evidence = fn(rule, form, db)
    except (KeyError, IndexError, TypeError, ValueError, re.error) as e:
        # 規則參數寫錯（例如 in_list 沒給 allowed、regex 寫錯）：只讓這一條出錯，不影響其他規則
        return RuleResult(rule_id=rule.id, executor="program", status=Status.RULE_ERROR,
                          reason=f"規則參數或資料庫設定有誤（{type(e).__name__}）：{e}")
    if ok is None:
        return RuleResult(rule_id=rule.id, executor="program", status=Status.UNSURE,
                          evidence=evidence, reason="程式看不出結果，請人確認")
    if ok:
        return RuleResult(rule_id=rule.id, executor="program", status=Status.PASS)
    return RuleResult(rule_id=rule.id, executor="program", status=Status.FAIL, severity=rule.severity,
                      message=rule.message or rule.text, evidence=evidence)
