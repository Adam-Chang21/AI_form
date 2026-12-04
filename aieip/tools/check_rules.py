"""檢查審核規則檔有沒有寫錯（欄位 ID 對不上、參數缺漏、regex 錯）。不需要模型。

    python -m aieip.tools.check_rules                                    # 檢查兩份示範規則
    python -m aieip.tools.check_rules 規則.json --template 欄位定義.json   # 對照欄位定義檔
    python -m aieip.tools.check_rules 規則.json --form ECN                # 對照資料庫裡已覆核的表單種類
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..core import store
from ..core.audit import load_ruleset, load_template, template_from_schema, validate_ruleset
from ..core.config import PROJECT_ROOT, section


def demo_dir() -> Path:
    return PROJECT_ROOT / section("audit").get("demo_dir", "aieip/tests/audit_demo")


def template_for_form(name: str):
    """資料庫裡名稱為 name 的表單種類 → 欄位定義檔；找不到回傳 None。"""
    hit = next((s for s in store.list_form_types() if s.name == name.strip()), None)
    return None if hit is None else template_from_schema(store.load_form_type(hit.id).schema)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="檢查審核規則檔")
    ap.add_argument("rules", nargs="?", help="規則檔；省略則檢查示範規則")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--template", help="欄位定義檔（JSON）")
    g.add_argument("--form", help="資料庫裡的表單種類名稱（用覆核完成的欄位對照）")
    args = ap.parse_args(argv)

    if args.rules is None:
        d = demo_dir()
        pairs = [(d / "rules/ecn_demo.json", load_template(d / "templates/ecn.json")),
                 (d / "rules/commission_demo.json", load_template(d / "templates/commission.json"))]
    else:
        tpl = None
        if args.template:
            tpl = load_template(args.template)
        elif args.form:
            tpl = template_for_form(args.form)
            if tpl is None:
                print(f"資料庫裡沒有表單種類「{args.form}」", file=sys.stderr)
                return 2
        pairs = [(Path(args.rules), tpl)]

    bad = 0
    for rules_path, tpl in pairs:
        problems = validate_ruleset(load_ruleset(rules_path), tpl)
        note = "" if tpl is not None else "（沒有對照欄位定義，只檢查規則本身）"
        print(f"{Path(rules_path).name}：{'沒問題' if not problems else f'{len(problems)} 個問題'}{note}")
        for p in problems:
            print("  -", p)
        bad += len(problems)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
