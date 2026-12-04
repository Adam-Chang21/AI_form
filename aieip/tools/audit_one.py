"""審核一份表單，印出每條規則的結果。需要本機 Ollama（--no-llm 只跑程式規則）。

    python -m aieip.tools.audit_one                    # 第 1 份合成 ECN
    python -m aieip.tools.audit_one NTDZ193            # 合成 ECN 的編號
    python -m aieip.tools.audit_one CP-2026-047        # 合成佣金申請的單號
    python -m aieip.tools.audit_one 表單.json --rules 規則.json   # 自己的表單＋規則
    python -m aieip.tools.audit_one NTDZ193 --no-llm   # 只跑程式規則
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..core.audit import (SEVERITY_ZH, STATUS_ZH, FilledForm, Status, audit_form, get_client, load_db,
                          load_ruleset)
from .check_rules import demo_dir

SETS = [("ecn_synthetic.json", "ecn_demo.json"), ("commission_synthetic.json", "commission_demo.json")]
EXEC_ZH = {"program": "程式", "ai": "AI", "ai_facts": "AI 抽事實＋程式"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="審核一份表單")
    ap.add_argument("form", nargs="?", help="合成表單的編號，或表單 JSON 檔；省略則用第 1 份合成 ECN")
    ap.add_argument("--rules", help="規則檔（表單是 JSON 檔時必填）")
    ap.add_argument("--db", help="資料庫資料夾（每個 .json 是一張表）；預設用合成資料庫")
    ap.add_argument("--model", help="改用其他模型，例如 qwen3.5:9b")
    ap.add_argument("--no-llm", action="store_true", help="不呼叫模型，只跑程式規則")
    args = ap.parse_args(argv)
    d = demo_dir()

    if args.form and args.form.endswith(".json"):
        if not args.rules:
            ap.error("表單是 JSON 檔時要給 --rules")
        form = FilledForm.model_validate(json.loads(Path(args.form).read_text(encoding="utf-8")))
        rules_path = Path(args.rules)
    else:
        found = None
        for forms_file, rules_file in SETS:
            docs = json.loads((d / "forms" / forms_file).read_text(encoding="utf-8"))["docs"]
            doc = next((x for x in docs if x["form"]["doc_id"] == args.form), None) if args.form else docs[0]
            if doc:
                found = (doc, rules_file)
                break
        if not found:
            print(f"找不到 {args.form}", file=sys.stderr)
            return 2
        doc, rules_file = found
        print(f"測試案例：{doc['case']}（應該不通過：{'、'.join(doc['expected']) or '無'}）")
        form = FilledForm.model_validate(doc["form"])
        rules_path = Path(args.rules) if args.rules else d / "rules" / rules_file

    client = None if args.no_llm else get_client(model=args.model)
    errs: list[str] = []
    res = audit_form(form, load_ruleset(rules_path), client, errs, db=load_db(args.db or d / "db"))

    print(f"表單 {res.doc_id}（{res.form_type}），模型 {res.model or '無'}，共 {res.total_ms / 1000:.1f} 秒")
    print(f"規則版本 {res.ruleset_version}，prompt {res.prompt_versions}，審核時間 {res.reviewed_at}\n")
    order = {Status.RULE_ERROR: 0, Status.FAIL: 1, Status.UNSURE: 2, Status.AI_FAILED: 3}
    for r in sorted(res.results, key=lambda r: order.get(r.status, 3)):
        tag = SEVERITY_ZH[r.severity] if r.severity else STATUS_ZH[r.status]
        line = f"[{tag}] {r.rule_id}（{EXEC_ZH[r.executor]}）"
        if r.status == Status.FAIL:
            line += f"：{r.message}"
        print(line)
        if r.evidence:
            print(f"    證據：{r.evidence}")
        if r.facts:
            print(f"    事實：{'、'.join(f'{k}={v}' for k, v in r.facts.items())}" +
                  (f" → 推出 {r.derived}" if r.derived is not None else ""))
        if r.reason and r.status != Status.PASS and (r.executor != "program" or r.status != Status.FAIL):
            print(f"    理由：{r.reason}（{r.latency_ms / 1000:.1f} 秒）")
    for e in errs:
        print("錯誤：", e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
