"""AI 判斷的實驗：每類問題分開，比較 3 種問法 × 2 個模型（docs/llm_design.md 第 7.2 節）。

用法：
    python -m aieip.tools.experiment                         # 4 類全部，結果寫到 docs/experiments/<今天日期>/
    python -m aieip.tools.experiment multiple type           # 只跑指定的類別
    python -m aieip.tools.experiment --score-only docs/experiments/2026-11-06   # 不呼叫模型，只重新計分

類別：matrix 勾選矩陣、keep 規則不確定的欄位、multiple 能不能複選、type 型別不確定。
問法：
    binary     一次一問・二元輸出：一題一個請求，只回答 yes 或 no。
    formatted  一次一問・格式化輸出：一題一個請求，以 JSON 回答，除了 yes／no 還給出內容（標籤、型別或選項）。
    unified    統一詢問・格式化輸出：同一份範本、同一類的題目合成一個請求（每次最多 12 題），以 JSON 的 items 逐題回答。
不變的：題目（由 aieip/tests/golden/ 的標準答案產生）、參數（temperature 0、seed 0、think false、num_ctx 2048、
num_predict 1024、不用 system prompt）。

輸出（--out 指定的資料夾）：
    questions.json  題目與標準答案
    requests.json   每個請求的模型、問法、提示詞、模型原始回應、tokens 數、秒數
    answers.json    每個模型 × 問法 × 題目的回答
    results.md      計分表

計分：
- 題目層級：每題的回答和標準答案比對。
- 套用後：把這一類的回答套用到 12 份範本，其他類照現行程式（CURRENT）的回答，以 evaluate 的方式計算（啟用的欄位）；
  改對／改錯／多抓是和「這一類不問 AI」相比。
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
import time
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from aieip.core.config import section
from aieip.core.detect import detect_fields, detect_rules
from aieip.core.llm.client import FakeClient
from aieip.tools.legacy_prompts import context, keep_prompt, matrix_prompt, multiple_prompt, prompt_label
from aieip.core.models import FIELD_TYPES, FieldCandidate
from aieip.core.parsers import parse
from aieip.core.schema import build_schema
from aieip.tools.evaluate import Golden, Item, diff, evaluate_fields, evaluate_rules, find_goldens, match, norm_label
from aieip.tools.field_marks import loc_dict


def _items(cands: list[FieldCandidate]) -> list[Item]:
    """偵測結果（尚未組樹）→ 評估用的欄位節點，和偵測結果一一對應。"""
    from aieip.core.detect import split_node
    out = []
    for c in cands:
        cell, para = split_node(c.location.node)
        out.append(Item(label=c.label, type=c.type, at=cell or "", para=para, options=list(c.options),
                        multiple=c.multiple, enabled=c.confidence != "low", parents=tuple(p.label for p in c.parents),
                        children=[("／".join([*(p.label for p in ch.parents), ch.label]), ch.type)
                                  for ch in c.children] or None if c.type == "detail_table" else None))
    return out


def _key(doc, c: FieldCandidate) -> list:
    """題目的識別：位置（區塊、列、欄、格內段落）＋標籤。"""
    L = loc_dict(doc, c.location) or {}
    return [L.get("block"), L.get("row"), L.get("col"), L.get("paragraph"), prompt_label(c)]

ROOT = Path(__file__).resolve().parents[2]
KINDS = {"matrix": "勾選矩陣", "keep": "規則不確定的欄位", "multiple": "能不能複選", "type": "型別不確定"}
METHODS = {"binary": "一次一問・二元輸出", "formatted": "一次一問・格式化輸出", "unified": "統一詢問・格式化輸出"}
MODELS = ["qwen3.5:4b", "qwen2.5:7b-instruct"]
CURRENT = {"matrix": ("qwen3.5:4b", "binary"), "keep": ("qwen3.5:4b", "binary"),
           "multiple": ("qwen3.5:4b", "formatted")}          # 第 2 版提示詞（2026-12-03 以前實際流程）使用的組合
NUM_CTX = 2048
NUM_PREDICT = 1024
CHUNK = 12
UNSCORED = {("request-for-information-template-12", "Information/Data Analysis Requested"),   # 填寫區在繪圖方框中
            ("requisition-form-05", "Type of Purchase")}      # 從語意看也可以算成可複選的矩陣

YN = {"type": "string", "enum": ["yes", "no"]}
STR_LIST = {"type": "array", "items": {"type": "string"}}
TYPE_ENUM = {"type": "string", "enum": list(FIELD_TYPES)}
TYPE_ZH = {"text": "文字", "number": "數字", "date": "日期", "choice": "選項（從幾個選項中選）",
           "checkbox": "單一勾選框", "detail_table": "明細表"}


def obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props)}


# ================================================================ 題目

def build_questions(goldens: list[Golden] | None = None) -> list[dict]:
    goldens = goldens or find_goldens()
    out: list[dict] = []

    def add(**q):
        q["id"] = len(out)
        q.setdefault("scored", (q["doc"], q["label"]) not in UNSCORED)
        out.append(q)

    for g in goldens:
        doc = parse(g.template)
        cands = detect_rules(doc)
        preds = _items(cands)
        pairs, _ = match(g.items, preds)
        gold_of = {id(p.pred): p.gold for p in pairs if p.pred is not None}
        for c, it in zip(cands, preds):
            if c.location.node is None:
                continue
            gi = gold_of.get(id(it))
            own, near = context(doc, c.location)
            L = c.location
            label = prompt_label(c)
            base = dict(doc=g.name, label=label, own=own, near=near, key=_key(doc, c),
                        span=list(L.span) if L.span else None)
            if c.confidence == "low":
                add(kind="keep", **base, gold="yes" if gi else "no",
                    gold_label=gi.path_label.replace("／", "－") if gi else None, gold_type=gi.type if gi else None,
                    program_prompt=keep_prompt(doc, label, c.location))
            if c.type == "choice" and c.detected_by != "T5" and len(c.options) >= 2 and gi and gi.multiple is not None:
                add(kind="multiple", **base, options=list(c.options), rule_multiple=bool(c.multiple),
                    gold="yes" if gi.multiple else "no",
                    program_prompt=multiple_prompt(doc, label, list(c.options), c.location))
            if c.type_uncertain and gi:
                add(kind="type", **base, rule_type=c.type, gold=gi.type)
        # 勾選矩陣：規則實際會問的列（同一列 2 個以上空白格）
        # （和 llm/review.merge_matrices 相同：同一列的欄位上層相同，欄位標籤就是欄標題）
        rows: dict[tuple, list] = defaultdict(list)
        for c in cands:
            if c.detected_by == "T5" and c.type != "choice" and c.parents:
                rows[tuple((p.label, p.node) for p in c.parents)].append(c)
        for grp in rows.values():
            if len(grp) < 2:
                continue
            row_label, headers = grp[0].parents[-1].label, [c.label for c in grp]
            yes = any(norm_label(i.label) == norm_label(row_label) and i.options
                      and [norm_label(o) for o in i.options] == [norm_label(h) for h in headers] for i in g.items)
            add(kind="matrix", doc=g.name, label=row_label, headers=headers, gold="yes" if yes else "no",
                program_prompt=matrix_prompt(headers))
        # 勾選矩陣的負例：明細表的欄標題（不應合併）
        for i in g.items:
            if i.type != "detail_table":
                continue
            heads = [c[0] for c in i.children]
            plain = [h for h in heads if "／" not in h]
            add(kind="matrix", doc=g.name, label=i.label, headers=plain, gold="no")
            sub = [h.split("／", 1)[1] for h in heads if "／" in h]
            if sub:
                add(kind="matrix", doc=g.name, label=heads[-1].split("／", 1)[0], headers=sub, gold="yes")
    return out


# ================================================================ 問法

def _body(q: dict) -> str:
    return f"所在文字：{q['own']}\n{q['near']}"


def _heads(q: dict) -> str:
    return "".join(f"「{h}」" for h in q["headers"])


_KEEP_TYPES = "、".join(FIELD_TYPES)
_TYPE_TYPES = "、".join(f"{t} {TYPE_ZH[t]}" for t in FIELD_TYPES)


def _question(q: dict) -> str:
    if q["kind"] == "multiple":
        opts = "".join(f"「{o}」" for o in q["options"])
        return f"表單範本中，「{q['label']}」這一題的選項有{opts}。這些選項可以同時勾選多個嗎？"
    return f"表單範本中，「{q['label']}」這個欄位要填的是{TYPE_ZH[q['rule_type']]}嗎？"


# 格式化輸出時另外要求的內容：（提示詞中的說明, JSON Schema）
_EXTRA = {
    "keep": (f"label（欄位名稱）、type（{_KEEP_TYPES} 其中之一）", {"label": {"type": "string"}, "type": TYPE_ENUM}),
    "matrix": ("options（選項清單）", {"options": STR_LIST}),
    "multiple": ("options（選項清單）", {"options": STR_LIST}),
    "type": (f"type（若不是，正確的型別：{_TYPE_TYPES} 其中之一）", {"type": TYPE_ENUM}),
}


def single_prompt(q: dict, method: str) -> tuple[str, dict]:
    kind = q["kind"]
    if method == "binary":
        schema = obj({"answer": YN})
        if kind == "keep":
            return q["program_prompt"], schema
        if kind == "matrix":
            return matrix_prompt(q["headers"]), schema
        return f"{_question(q)}只回答 yes 或 no。\n{_body(q)}", schema
    desc, props = _EXTRA[kind]
    schema = obj({"answer": YN, **props})
    if kind == "keep":
        return (f"表單範本中，「{q['label']}」這個位置是要讓人填寫的欄位嗎？"
                f"以 JSON 回答：answer（yes 或 no）、{desc}。\n{_body(q)}"), schema
    if kind == "matrix":
        return (f"表格的一列中，欄標題{_heads(q)}下方各有一個空白格。這些空白格是同一題的選項（只能勾一個）嗎？"
                f"以 JSON 回答：answer（yes 或 no）、{desc}。"), schema
    return f"{_question(q)}以 JSON 回答：answer（yes 或 no）、{desc}。\n{_body(q)}", schema


def unified_prompt(qs: list[dict]) -> tuple[str, dict]:
    kind = qs[0]["kind"]
    desc, props = _EXTRA[kind]
    n = len(qs)
    if kind == "keep":
        items = "\n\n".join(f"[{i + 1}] 「{q['label']}」\n{_body(q)}" for i, q in enumerate(qs))
        prompt = (f"表單範本中有以下 {n} 個位置。逐一判斷每個位置是不是要讓人填寫的欄位，"
                  f"以 JSON 回答 items，每一項：id、answer（yes 或 no）、{desc}。\n\n{items}")
    elif kind == "matrix":
        items = "\n".join(f"[{i + 1}] 欄標題{_heads(q)}" for i, q in enumerate(qs))
        prompt = (f"以下是表格中的 {n} 列，每列的欄標題下方各有一個空白格。逐一判斷每一列的空白格是不是同一題的選項（只能勾一個），"
                  f"以 JSON 回答 items，每一項：id、answer（yes 或 no）、{desc}。\n\n{items}")
    else:
        items = "\n\n".join(f"[{i + 1}] {_question(q)}\n{_body(q)}" for i, q in enumerate(qs))
        lead = f"表單範本中有以下 {n} 個欄位" if kind == "type" else f"表單範本中有以下 {n} 題選擇題"
        prompt = f"{lead}，逐一回答每一題，以 JSON 回答 items，每一項：id、answer（yes 或 no）、{desc}。\n\n{items}"
    schema = obj({"items": {"type": "array", "items": obj({"id": {"type": "integer"}, "answer": YN, **props})}})
    return prompt, schema


# ================================================================ 呼叫模型

def chat(endpoint: str, model: str, prompt: str, schema: dict) -> dict:
    body = {"model": model, "stream": False, "think": False, "keep_alive": "10m", "format": schema,
            "messages": [{"role": "user", "content": prompt}],
            "options": {"temperature": 0, "seed": 0, "num_ctx": NUM_CTX, "num_predict": NUM_PREDICT}}
    req = urllib.request.Request(endpoint + "/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
    t = time.perf_counter()
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.loads(r.read())
    return {"content": d["message"]["content"], "tokens_in": d.get("prompt_eval_count"),
            "tokens_out": d.get("eval_count"), "seconds": round(time.perf_counter() - t, 3)}


def _load(content: str):
    try:
        return json.loads(content)
    except ValueError:
        return None


def run(questions: list[dict], kinds: list[str], models: list[str], endpoint: str) -> tuple[list, list]:
    requests, answers = [], []
    for model in models:
        chat(endpoint, model, "hi", obj({"answer": YN}))              # 先載入模型，不計時間
        for kind in kinds:
            qs = [q for q in questions if q["kind"] == kind]
            for method in ("binary", "formatted"):
                for q in qs:
                    prompt, schema = single_prompt(q, method)
                    r = chat(endpoint, model, prompt, schema)
                    requests.append({"model": model, "kind": kind, "method": method, "questions": [q["id"]],
                                     "prompt": prompt, **r})
                    out = _load(r["content"])
                    answers.append({"model": model, "method": method, "q": q["id"],
                                    "out": out if isinstance(out, dict) else None})
            groups: dict[str, list] = defaultdict(list)
            for q in qs:
                groups[q["doc"]].append(q)
            for group in groups.values():
                for s in range(0, len(group), CHUNK):
                    part = group[s:s + CHUNK]
                    prompt, schema = unified_prompt(part)
                    r = chat(endpoint, model, prompt, schema)
                    requests.append({"model": model, "kind": kind, "method": "unified",
                                     "questions": [q["id"] for q in part], "prompt": prompt, **r})
                    got = {}
                    out = _load(r["content"])
                    for it in (out or {}).get("items", []) if isinstance(out, dict) else []:
                        i = it.get("id")
                        if isinstance(i, int) and 1 <= i <= len(part) and i not in got:
                            got[i] = it
                    for k, q in enumerate(part):
                        answers.append({"model": model, "method": "unified", "q": q["id"], "out": got.get(k + 1)})
            print(f"{model} {KINDS[kind]} 完成", file=sys.stderr, flush=True)
    return requests, answers


# ================================================================ 計分

def _answer(out) -> str | None:
    a = out.get("answer") if isinstance(out, dict) else None
    return a if a in ("yes", "no") else None


@dataclass
class Applied:
    precision: float
    recall: float
    type_acc: float
    attr_acc: float
    results: list


class Scorer:
    def __init__(self, questions: list[dict], answers: list[dict]):
        self.qs = questions
        self.ans: dict[tuple, dict] = defaultdict(dict)        # (kind, model, method) → {題目 id: 回答}
        for a in answers:
            q = questions[a["q"]]
            self.ans[(q["kind"], a["model"], a["method"])][a["q"]] = a["out"]
        self.goldens = find_goldens(sorted({q["doc"] for q in questions}))   # 只評估題目出自的範本
        self.docs = {g.name: parse(g.template) for g in self.goldens}
        self.rules = {g.name: evaluate_rules(g) for g in self.goldens}

    def combos(self, kind: str) -> list[tuple[str, str]]:
        return [(m, me) for (k, m, me) in self.ans if k == kind]

    # ---------------------------------------------------------------- 套用後
    def applied(self, override: dict[str, dict | None]) -> Applied:
        """override：類別 → {題目 id: 回答}（None 表示這一類不問 AI）；沒指定的類別照 CURRENT。"""
        chosen = {}
        for kind in KINDS:
            if kind in override:
                chosen[kind] = override[kind] or {}
            elif kind in CURRENT:
                chosen[kind] = self.ans.get((kind, *CURRENT[kind]), {})
            else:
                chosen[kind] = {}
        prompt_answer: dict[str, dict[str, str]] = defaultdict(dict)
        type_change: dict[str, dict[str, str]] = defaultdict(dict)
        for kind, got in chosen.items():
            for qid, out in got.items():
                q = self.qs[qid]
                a = _answer(out)
                if a is None:
                    continue
                if kind == "type":
                    if a == "no" and out.get("type") in FIELD_TYPES:
                        type_change[q["doc"]][json.dumps(q["key"], ensure_ascii=False)] = out["type"]
                elif q.get("program_prompt"):
                    prompt_answer[q["doc"]].setdefault(q["program_prompt"], a)
        res = []
        for g in self.goldens:
            doc = self.docs[g.name]
            pa = prompt_answer[g.name]
            fake = FakeClient(lambda p, pa=pa: {"answer": pa[p], "options": []} if p in pa else None)
            cands = detect_fields(doc, None, fake)
            tc = type_change[g.name]
            for c in cands:
                k = json.dumps(_key(doc, c), ensure_ascii=False)
                if k in tc:
                    c.type = tc[k]
            res.append(evaluate_fields(g, doc, build_schema(g.name, doc, cands).fields))
        e = [r.enabled for r in res]
        return Applied(sum(x.matched for x in e) / sum(x.n_pred for x in e),
                       sum(x.matched for x in e) / sum(x.n_gold for x in e),
                       sum(x.type_ok for x in e) / sum(x.matched for x in e),
                       sum(x.attr_ok for x in e) / sum(x.attr_total for x in e), res)

    @staticmethod
    def changes(base: Applied, new: Applied) -> tuple[int, int, int]:
        fixed = broken = extra = 0
        for b, n in zip(base.results, new.results):
            d = diff(b, n)
            fixed += len(d.fixed)
            broken += len(d.broken)
            extra += len(d.new_extra)
        return fixed, broken, extra

    # ---------------------------------------------------------------- 題目層級
    def question_stats(self, kind: str, got: dict) -> dict:
        qs = [q for q in self.qs if q["kind"] == kind and q["scored"]]
        s = defaultdict(int)
        s["n"] = len(qs)
        wrong = []
        for q in qs:
            out = got.get(q["id"])
            a = _answer(out)
            if a is None:
                s["none"] += 1
                continue
            if kind == "type":
                rule_wrong = q["rule_type"] != q["gold"]
                s["rule_wrong"] += rule_wrong
                if a == "no":
                    s["caught" if rule_wrong else "false_alarm"] += 1
                new = out.get("type") if a == "no" and out.get("type") in FIELD_TYPES else q["rule_type"]
                s["ok_after"] += new == q["gold"]
                s["fixed"] += rule_wrong and new == q["gold"]
                s["broken"] += (not rule_wrong) and new != q["gold"]
                if (a == "no") != rule_wrong or (rule_wrong and new != q["gold"] and a == "no"):
                    wrong.append(f"{q['doc']}「{q['label']}」規則 {q['rule_type']}、答案 {q['gold']}：回答 {a}"
                                 + (f"，型別 {out.get('type')}" if "type" in (out or {}) else ""))
                continue
            ok = a == q["gold"]
            s["ok"] += ok
            if not ok:
                wrong.append(f"{q['doc']}「{q['label']}」答案 {q['gold']}：回答 {a}")
            if kind == "keep":
                s["del_wrong"] += q["gold"] == "yes" and a == "no"
                s["keep_wrong"] += q["gold"] == "no" and a == "yes"
                if q["gold"] == "yes" and "label" in out:
                    s["content_n"] += 1
                    s["label_ok"] += norm_label(str(out.get("label", ""))) == norm_label(q["gold_label"])
                    s["type_ok"] += out.get("type") == q["gold_type"]
            if kind == "multiple":
                rule = "yes" if q["rule_multiple"] else "no"
                s["fixed"] += rule != q["gold"] and ok
                s["broken"] += rule == q["gold"] and not ok
            if kind in ("matrix", "multiple") and "options" in (out or {}):
                want = q["headers"] if kind == "matrix" else q["options"]
                if kind == "multiple" or q["gold"] == "yes":
                    s["content_n"] += 1
                    s["options_ok"] += [norm_label(str(o)) for o in out["options"]] == [norm_label(o) for o in want]
        s["wrong"] = wrong
        return s


def _pct(x: float) -> str:
    return f"{x:.1%}"


def write_results(out_dir: Path, questions: list[dict], answers: list[dict], requests: list[dict]) -> str:
    sc = Scorer(questions, answers)
    lines = ["# 實驗計分表", "",
             f"由 `python -m aieip.tools.experiment --score-only {out_dir.relative_to(ROOT).as_posix()}` 產生。",
             "「套用後」：這一類照各組合的回答，其他類照現行程式；改對、改錯、多抓是和「這一類不問 AI」相比。", ""]
    secs: dict[tuple, float] = defaultdict(float)
    over: dict[tuple, int] = defaultdict(int)
    for r in requests:
        k = (r["kind"], r["model"], r["method"])
        secs[k] += r["seconds"]
        over[k] += (r["tokens_in"] or 0) + (r["tokens_out"] or 0) >= NUM_CTX
    for kind, name in KINDS.items():
        combos = sc.combos(kind)
        if not combos:
            continue
        qs = [q for q in questions if q["kind"] == kind]
        scored = [q for q in qs if q["scored"]]
        lines += [f"## {name}", "",
                  f"題目 {len(scored)} 題（不計分 {len(qs) - len(scored)} 題）。" + (
                      f"標準答案 yes {sum(q['gold'] == 'yes' for q in scored)} 題、no {sum(q['gold'] == 'no' for q in scored)} 題。"
                      if kind != "type" else
                      f"規則型別錯 {sum(q['rule_type'] != q['gold'] for q in scored)} 個。"), ""]
        base = sc.applied({kind: None})
        head = {"matrix": "| 模型 | 問法 | 答對 | 選項正確 |",
                "keep": "| 模型 | 問法 | 答對 | 刪錯 | 留錯 | 標籤正確 | 型別正確 |",
                "multiple": "| 模型 | 問法 | 答對 | 改對 | 改錯 | 選項正確 |",
                "type": "| 模型 | 問法 | 抓到規則錯 | 誤報 | 套用後答對 | 改對 | 改錯 |"}[kind]
        tail = " 無回答 | 套用後 precision／recall | 型別 | 選項／複選／子欄位 | 改對 | 改錯 | 多抓 | 時間 | 超出 num_ctx |"
        cols = head.count("|") - 1 + tail.count("|")
        lines += [head + tail, "|" + "---|" * cols]
        lines.append(f"| 這一類不問 AI | — |" + " — |" * (head.count("|") - 3) + " — | "
                     f"{_pct(base.precision)} / {_pct(base.recall)} | {_pct(base.type_acc)} | {_pct(base.attr_acc)} | "
                     f"— | — | — | — | — |")
        wrong_lines = []
        for model, method in sorted(combos, key=lambda c: (MODELS.index(c[0]) if c[0] in MODELS else 9,
                                                           list(METHODS).index(c[1]))):
            got = sc.ans[(kind, model, method)]
            s = sc.question_stats(kind, got)
            ap = sc.applied({kind: got})
            fixed, broken, extra = sc.changes(base, ap)
            fmt = method != "binary"
            n, cn = s["n"], s["content_n"]

            def frac(key: str, total: int) -> str:
                return f"{s[key]}/{total}" if fmt else "—"
            if kind == "matrix":
                mid = f"{s['ok']}/{n} | {frac('options_ok', cn)} |"
            elif kind == "keep":
                mid = f"{s['ok']}/{n} | {s['del_wrong']} | {s['keep_wrong']} | {frac('label_ok', cn)} | {frac('type_ok', cn)} |"
            elif kind == "multiple":
                mid = f"{s['ok']}/{n} | {s['fixed']} | {s['broken']} | {frac('options_ok', cn)} |"
            else:
                rw = s["rule_wrong"]
                after = frac("ok_after", n) if fmt else "—（只加註）"
                fx = s["fixed"] if fmt else "—"
                bk = s["broken"] if fmt else "—"
                mid = f"{s['caught']}/{rw} | {s['false_alarm']}/{n - rw} | {after} | {fx} | {bk} |"
            k = (kind, model, method)
            mark = "**" if CURRENT.get(kind) == (model, method) else ""
            lines.append(f"| {mark}{model}{mark} | {mark}{METHODS[method]}{mark} | {mid} {s['none']} | "
                         f"{_pct(ap.precision)} / {_pct(ap.recall)} | {_pct(ap.type_acc)} | {_pct(ap.attr_acc)} | "
                         f"{fixed} | {broken} | +{extra} | {secs[k]:.0f} 秒 | {over[k]} |")
            if s["wrong"]:
                wrong_lines.append(f"- {model}・{METHODS[method]}：")
                wrong_lines += [f"  - {w}" for w in s["wrong"]]
        lines += ["", "粗體為現行程式使用的組合。" if kind in CURRENT else "現行程式不問這一類。", "",
                  "<details><summary>答錯的題目</summary>", "", *wrong_lines, "", "</details>", ""]
    text = "\n".join(lines)
    (out_dir / "results.md").write_text(text, encoding="utf-8", newline="\n")
    return text


# ================================================================ 主程式

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="AI 判斷的實驗：每類問題分開，比較 3 種問法 × 2 個模型")
    ap.add_argument("kinds", nargs="*", help="類別；省略則全部：" + "、".join(
        f"{k} {v}" for k, v in KINDS.items()))
    ap.add_argument("--out", type=Path, help="輸出資料夾，預設 docs/experiments/<今天日期>")
    ap.add_argument("--models", nargs="+", default=MODELS)
    ap.add_argument("--score-only", type=Path, metavar="DIR", help="不呼叫模型，只重新計分 DIR 裡的結果")
    args = ap.parse_args(argv)
    if args.score_only:
        d = args.score_only.resolve()
        load = lambda n: json.loads((d / n).read_text(encoding="utf-8"))  # noqa: E731
        print(write_results(d, load("questions.json"), load("answers.json"), load("requests.json")))
        return 0
    kinds = args.kinds or list(KINDS)
    bad = [k for k in kinds if k not in KINDS]
    if bad:
        ap.error(f"不認得的類別：{'、'.join(bad)}（可用：{'、'.join(KINDS)}）")
    out_dir = (args.out or ROOT / "docs" / "experiments" / datetime.date.today().isoformat()).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    questions = build_questions()
    endpoint = section("llm").get("endpoint", "http://127.0.0.1:11434").rstrip("/")
    requests, answers = run(questions, kinds, args.models, endpoint)
    dump = lambda n, x: (out_dir / n).write_text(json.dumps(x, ensure_ascii=False, indent=1),  # noqa: E731
                                                 encoding="utf-8", newline="\n")
    dump("questions.json", questions)
    dump("requests.json", requests)
    dump("answers.json", answers)
    print(write_results(out_dir, questions, answers, requests))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
