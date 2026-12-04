"""以標準答案評估欄位偵測結果。

用法：
    python -m aieip.tools.evaluate                     # 評估 aieip/tests/golden/ 下全部標準答案
    python -m aieip.tools.evaluate ECN -v              # 只評估 ECN，並列出每個欄位的比對結果
    python -m aieip.tools.evaluate --llm               # 同時評估「規則＋LLM」（需本機 Ollama），列出兩者差異

標準答案檔 `<名稱>.expected.json` 與範本檔放在同一個目錄，格式見 aieip/tests/golden/ECN.expected.json：
fields 是欄位樹（群組節點 type 為 group），at 是文件樹路徑（例如 T1/R2/C3/P2、P5）。

比對方式（欄位樹攤平成欄位節點，群組不計；明細表的子欄位當作明細表的屬性比較）：
1. 先依位置配對：at 所在的儲存格（或表格外段落）相同，且標準答案指定了格內第幾段時段落也要相同。
   標準答案的 at 可寫成清單：第一個為主要位置，其餘為同樣可接受的位置（例如方框被切成多個儲存格時，方框內任一格）。
2. 同一位置有多個欄位時，依標籤相似度一對一配對（相似度高者優先）。
3. 配對成功後，再比較標籤、上層（樹上的上層標籤序列）、型別、選項、是否複選、明細表子欄位。

指標：
- precision：偵測出的欄位中，有對應到標準答案的比例（找得準不準）
- recall：標準答案中，有被偵測到的比例（找得全不全）
- 「啟用」只計高信心欄位（覆核時預設勾選的）；「含低信心」把預設不啟用的欄位也算進去。
- --llm 另外列出「LLM 改錯」：只用規則時完全正確（啟用、標籤、型別、選項都對），加上 LLM 後變錯的欄位；
  以及「LLM 多抓」：加上 LLM 後新增的啟用多抓。驗收標準是兩者都為 0（docs/llm_design.md 第 7 節）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from aieip.core.detect import detect_fields, detect_rules, split_node
from aieip.core.ir import Document
from aieip.core.parsers import parse
from aieip.core.schema import GROUP, Field, build_schema

GOLDEN_DIR = Path(__file__).resolve().parents[1] / "tests" / "golden"


# ================================================================ 資料

@dataclass
class Item:
    label: str
    type: str
    at: str                                           # 所在的儲存格或表格外段落（路徑）
    para: int | None = None                           # 格內第幾段（0 起算）；整格為 None
    options: list[str] | None = None
    multiple: bool | None = None
    children: list[tuple[str, str]] | None = None     # 明細表子欄位：(路徑文字, 型別)
    enabled: bool = True
    alt_at: tuple[str, ...] = ()                      # 標準答案：其他可接受的位置（儲存格）
    ref: str = ""                                     # 偵測結果的欄位 id
    parents: tuple[str, ...] = ()                     # 樹上的上層標籤（由外到內）

    @property
    def path_label(self) -> str:
        return "／".join([*self.parents, self.label])


@dataclass
class Golden:
    name: str
    path: Path
    template: Path
    data: dict
    items: list[Item]


def _first(at: str | list[str]) -> str:
    return at if isinstance(at, str) else at[0]


def _rest(at: str | list[str]) -> tuple[str, ...]:
    return () if isinstance(at, str) else tuple(split_node(a)[0] for a in at[1:])


def _detail_children(nodes: list[dict], parents: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    """明細表的子欄位（含子欄位底下的群組）→ [(路徑文字, 型別)]。"""
    out = []
    for n in nodes:
        if n["type"] == GROUP:
            out += _detail_children(n.get("children", []), (*parents, n["label"]))
        else:
            out.append(("／".join([*parents, n["label"]]), n["type"]))
    return out


def _gold_items(nodes: list[dict], parents: tuple[str, ...] = ()) -> list[Item]:
    out = []
    for g in nodes:
        if g["type"] != GROUP:
            cell, para = split_node(_first(g["at"]))
            out.append(Item(
                label=g["label"], type=g["type"], at=cell, alt_at=_rest(g["at"]), para=para,
                options=g.get("options"), multiple=g.get("multiple"), parents=parents,
                children=_detail_children(g.get("children", [])) if g["type"] == "detail_table" else None))
        if g["type"] != "detail_table":
            out += _gold_items(g.get("children", []), (*parents, g["label"]))
    return out


def load_golden(path: Path) -> Golden:
    data = json.loads(path.read_text(encoding="utf-8"))
    name = path.name.removesuffix(".expected.json")
    return Golden(name, path, path.parent / data["template"], data, _gold_items(data["fields"]))


def find_goldens(names: list[str] | None = None, directory: Path = GOLDEN_DIR) -> list[Golden]:
    out = []
    for p in sorted(directory.glob("*.expected.json")):
        g = load_golden(p)
        if not names or g.name in names:
            out.append(g)
    return out


def _pred_children(nodes: list[Field], parents: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    out = []
    for n in nodes:
        if n.is_group:
            out += _pred_children(n.children, (*parents, n.label))
        else:
            out.append(("／".join([*parents, n.label]), n.type))
    return out


def items_from_fields(doc: Document, fields: list[Field]) -> list[Item]:
    """欄位樹 → 欄位節點清單（群組不計；明細表的子欄位當作明細表的屬性）。上層停用時視為停用。"""
    out = []

    def visit(nodes: list[Field], parents: tuple[str, ...], enabled: bool) -> None:
        for f in nodes:
            on = enabled and f.enabled
            if not f.is_group:
                cell, para = split_node(f.location.node if f.location else None)
                out.append(Item(
                    label=f.label, type=f.type, at=cell or "", para=para, options=list(f.options),
                    multiple=f.multiple, enabled=on, ref=f.id, parents=parents,
                    children=_pred_children(f.children) or None if f.type == "detail_table" else None))
            if f.type != "detail_table":
                visit(f.children, (*parents, f.label), on)

    visit(fields, (), True)
    return out


# ================================================================ 比對

def norm_label(s: str) -> str:
    """比對標籤用的正規化：統一全形／半形符號、去除空白與結尾的句點／冒號（「RFI No.」＝「RFI No」）。"""
    s = s.replace("（", "(").replace("）", ")").replace("－", "-").replace("—", "-").replace("＿", "_")
    return re.sub(r"\s+", "", s).rstrip(".．:：")


def label_sim(a: str, b: str) -> float:
    return SequenceMatcher(None, norm_label(a), norm_label(b)).ratio()


@dataclass
class Pair:
    gold: Item
    pred: Item | None
    sim: float = 0.0

    @property
    def label_ok(self) -> bool:
        return self.pred is not None and norm_label(self.pred.label) == norm_label(self.gold.label)

    @property
    def parents_ok(self) -> bool:
        return self.pred is not None and [norm_label(x) for x in self.pred.parents] == \
            [norm_label(x) for x in self.gold.parents]

    @property
    def type_ok(self) -> bool:
        return self.pred is not None and self.pred.type == self.gold.type

    @property
    def options_ok(self) -> bool | None:
        if self.gold.options is None or self.pred is None:
            return None
        return [norm_label(o) for o in self.pred.options or []] == [norm_label(o) for o in self.gold.options]

    @property
    def multiple_ok(self) -> bool | None:
        if self.gold.multiple is None or self.pred is None:
            return None
        return bool(self.pred.multiple) == self.gold.multiple

    @property
    def children_ok(self) -> bool | None:
        if self.gold.children is None or self.pred is None:
            return None
        return [(norm_label(a), t) for a, t in self.pred.children or []] == \
               [(norm_label(a), t) for a, t in self.gold.children]

    def problems(self) -> list[str]:
        if self.pred is None:
            return ["漏抓"]
        out = []
        if not self.label_ok:
            out.append(f"標籤「{self.pred.label}」")
        if not self.parents_ok:
            out.append(f"上層「{'／'.join(self.pred.parents) or '（無）'}」")
        if not self.type_ok:
            out.append(f"型別 {self.pred.type}")
        if self.options_ok is False:
            out.append(f"選項 {self.pred.options}")
        if self.multiple_ok is False:
            out.append("複選" if self.gold.multiple else "不應複選")
        if self.children_ok is False:
            out.append(f"子欄位 {self.pred.children}")
        if not self.pred.enabled:
            out.append("低信心（預設不啟用）")
        return out


def match(gold: list[Item], preds: list[Item]) -> tuple[list[Pair], list[Item]]:
    cand: list[tuple[float, int, int]] = []
    for gi, g in enumerate(gold):
        for pi, p in enumerate(preds):
            if (p.at != g.at and p.at not in g.alt_at) or (g.para is not None and p.para != g.para):
                continue
            cand.append((label_sim(g.label, p.label), gi, pi))
    cand.sort(key=lambda x: (-x[0], x[1], x[2]))
    g_used: dict[int, tuple[int, float]] = {}
    p_used: set[int] = set()
    for sim, gi, pi in cand:
        if gi in g_used or pi in p_used:
            continue
        g_used[gi] = (pi, sim)
        p_used.add(pi)
    pairs = [Pair(g, preds[g_used[i][0]], g_used[i][1]) if i in g_used else Pair(g, None)
             for i, g in enumerate(gold)]
    extra = [p for i, p in enumerate(preds) if i not in p_used]
    return pairs, extra


# ================================================================ 指標

@dataclass
class Scores:
    n_gold: int
    n_pred: int
    matched: int
    label_exact: int
    type_ok: int
    parents_ok: int = 0
    attr_total: int = 0           # 有選項／複選／子欄位要求的配對數
    attr_ok: int = 0
    pairs: list[Pair] = field(default_factory=list)
    extra: list[Item] = field(default_factory=list)

    @property
    def precision(self) -> float:
        return self.matched / self.n_pred if self.n_pred else 1.0

    @property
    def recall(self) -> float:
        return self.matched / self.n_gold if self.n_gold else 1.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0

    def as_dict(self) -> dict:
        m = self.matched or 1
        return {"precision": round(self.precision, 3), "recall": round(self.recall, 3), "f1": round(self.f1, 3),
                "label_exact": round(self.label_exact / m, 3), "parents_acc": round(self.parents_ok / m, 3),
                "type_acc": round(self.type_ok / m, 3),
                "attr_acc": round(self.attr_ok / self.attr_total, 3) if self.attr_total else None,
                "n_gold": self.n_gold, "n_pred": self.n_pred, "matched": self.matched}


def score(gold: list[Item], preds: list[Item]) -> Scores:
    pairs, extra = match(gold, preds)
    ok = [p for p in pairs if p.pred is not None]
    s = Scores(len(gold), len(preds), len(ok), sum(p.label_ok for p in ok), sum(p.type_ok for p in ok),
               sum(p.parents_ok for p in ok), pairs=pairs, extra=extra)
    for p in ok:
        checks = [c for c in (p.options_ok, p.multiple_ok, p.children_ok) if c is not None]
        if checks:
            s.attr_total += 1
            s.attr_ok += all(checks)
    return s


@dataclass
class Result:
    golden: Golden
    enabled: Scores
    all: Scores


def evaluate_fields(golden: Golden, doc: Document, fields: list[Field]) -> Result:
    preds = items_from_fields(doc, fields)
    return Result(golden, score(golden.items, [p for p in preds if p.enabled]), score(golden.items, preds))


def evaluate_rules(golden: Golden, cfg: dict | None = None) -> Result:
    """只用規則偵測後與標準答案比對（基準；正式流程一律含 AI）。"""
    doc = parse(golden.template)
    schema = build_schema(golden.name, doc, detect_rules(doc, cfg), source_filename=golden.template.name)
    return evaluate_fields(golden, doc, schema.fields)


def evaluate_with_llm(golden: Golden, client, cfg: dict | None = None) -> Result:
    """規則＋AI 偵測後與標準答案比對（和上傳時一樣給範本原檔：讀對角斜線、產生附圖）。連不上模型時拋出 LLMUnavailableError。"""
    doc = parse(golden.template)
    cands = detect_fields(doc, cfg, client, source=golden.template.read_bytes())
    schema = build_schema(golden.name, doc, cands, source_filename=golden.template.name)
    return evaluate_fields(golden, doc, schema.fields)


def _fully_ok(p: Pair) -> bool:
    return p.pred is not None and p.label_ok and p.parents_ok and p.type_ok and \
        all(c is not False for c in (p.options_ok, p.multiple_ok, p.children_ok))


@dataclass
class Diff:
    broken: list[str]        # 只用規則時完全正確、加上 LLM 後變錯
    fixed: list[str]         # 只用規則時不正確、加上 LLM 後完全正確
    new_extra: list[str]     # 加上 LLM 後新增的啟用多抓


def diff(rules: Result, llm: Result) -> Diff:
    a, b = rules.enabled, llm.enabled
    broken = [p.gold.path_label for p, q in zip(a.pairs, b.pairs) if _fully_ok(p) and not _fully_ok(q)]
    fixed = [p.gold.path_label for p, q in zip(a.pairs, b.pairs) if not _fully_ok(p) and _fully_ok(q)]
    old = {(e.at, e.para, e.label) for e in a.extra}
    new_extra = [e.path_label for e in b.extra if (e.at, e.para, e.label) not in old]
    return Diff(broken, fixed, new_extra)


# ================================================================ 輸出

def _fmt(s: Scores) -> str:
    d = s.as_dict()
    attr = "—" if d["attr_acc"] is None else f"{d['attr_acc']:.0%}"
    return (f"P {d['precision']:.0%}  R {d['recall']:.0%}  F1 {d['f1']:.0%}  "
            f"標籤 {d['label_exact']:.0%}  上層 {d['parents_acc']:.0%}  型別 {d['type_acc']:.0%}  選項/複選/子欄位 {attr}  "
            f"（答案 {d['n_gold']}、偵測 {d['n_pred']}、對到 {d['matched']}）")


def report(res: Result, verbose: bool = False) -> str:
    lines = [f"== {res.golden.name}（{res.golden.template.name}）",
             f"  啟用      ：{_fmt(res.enabled)}",
             f"  含低信心  ：{_fmt(res.all)}"]
    if verbose:
        lines.append("  -- 標準答案逐項（以「含低信心」比對）")
        for p in res.all.pairs:
            probs = p.problems()
            mark = "✓" if not probs else "✗"
            ref = f" ← {p.pred.ref}" if p.pred else ""
            where = p.gold.at + (f"/P{p.gold.para + 1}" if p.gold.para is not None else "")
            lines.append(f"  {mark} {p.gold.path_label}［{p.gold.type}］ {where}{ref}"
                         + (f"：{'、'.join(probs)}" if probs else ""))
        if res.all.extra:
            lines.append("  -- 多抓（標準答案中沒有）")
            for e in res.all.extra:
                low = "（低信心）" if not e.enabled else ""
                where = e.at + (f"/P{e.para + 1}" if e.para is not None else "")
                lines.append(f"  + {e.ref} {e.path_label}［{e.type}］ {where}{low}")
    return "\n".join(lines)


def _total(results: list[Result]) -> str:
    g = sum(r.enabled.n_gold for r in results)
    d = sum(r.enabled.n_pred for r in results)
    m = sum(r.enabled.matched for r in results)
    return f"P {m / d if d else 1:.1%}  R {m / g if g else 1:.1%}（答案 {g}、啟用 {d}、對到 {m}）"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="以標準答案評估欄位偵測")
    ap.add_argument("names", nargs="*", help="標準答案名稱（例如 ECN）；省略則評估全部")
    ap.add_argument("-v", "--verbose", action="store_true", help="列出每個欄位的比對結果")
    ap.add_argument("--json", action="store_true", help="以 JSON 輸出指標")
    ap.add_argument("--llm", action="store_true", help="同時評估「規則＋LLM」（需本機 Ollama）")
    args = ap.parse_args(argv)
    goldens = find_goldens(args.names or None)
    if not goldens:
        print("找不到標準答案", file=sys.stderr)
        return 1
    results = [evaluate_rules(g) for g in goldens]
    with_llm: list[Result] = []
    if args.llm:
        from aieip.core.llm import LLMUnavailableError, get_client
        try:
            client = get_client()
            with_llm = [evaluate_with_llm(g, client) for g in goldens]
        except LLMUnavailableError as e:
            print(e, file=sys.stderr)
            return 1
    if args.json:
        out = {r.golden.name: {"enabled": r.enabled.as_dict(), "all": r.all.as_dict()} for r in results}
        for r, x in zip(results, with_llm):
            d = diff(r, x)
            out[r.golden.name]["llm"] = {"enabled": x.enabled.as_dict(), "all": x.all.as_dict(),
                                         "broken": d.broken, "fixed": d.fixed, "new_extra": d.new_extra}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    for i, r in enumerate(results):
        print(report(r, args.verbose and not with_llm))
        if with_llm:
            x = with_llm[i]
            d = diff(r, x)
            print(f"  ＋LLM 啟用：{_fmt(x.enabled)}")
            print(f"  ＋LLM 含低信心：{_fmt(x.all)}")
            print(f"  LLM 改對 {len(d.fixed)}、改錯 {len(d.broken)}、多抓 +{len(d.new_extra)}")
            for kind, labels in (("改對", d.fixed), ("改錯", d.broken), ("多抓", d.new_extra)):
                for s in labels:
                    print(f"    {kind}：{s}")
            if args.verbose:
                print(report(x, True).split("\n", 3)[3])
    if len(results) > 1:
        print(f"== 整體（啟用）只用規則：{_total(results)}")
        if with_llm:
            print(f"== 整體（啟用）規則＋LLM：{_total(with_llm)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
