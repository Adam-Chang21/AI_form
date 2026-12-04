"""VLM（看圖片的模型）實驗：看範本畫面到底有沒有幫助（docs/llm_design.md 第 7.2 節）。

用法：
    python -m aieip.tools.vlm_experiment --skip-find      # 結果寫到 docs/experiments/<今天日期>-vlm/
    python -m aieip.tools.vlm_experiment --score-only docs/experiments/2026-11-21-vlm

實驗一（判斷題）：題目與標準答案同 aieip/tools/experiment.py（keep 規則不確定的欄位、multiple 能不能複選、type 型別不確定）。
三種給法，都要模型先寫理由再回答（JSON 欄位 reason 在 answer 前面）：
    text   只給文字：現行程式的提示詞（標籤、所在文字、右邊一格、下面一格，都是解析器整理出來的）
    image  只給畫面：附近畫面＋紅框，不給解析器整理的文字（標籤可能被規則合併錯、格子關係可能不對）
    both   文字＋畫面
image、both 另外要模型先描述紅框裡和旁邊看到什麼（seen），用來檢查模型是不是真的看到了畫面。
只給畫面答得出來，才表示畫面帶來文字沒有的資訊；理由裡提到的畫面內容是否正確，可以對照 seen 檢查。

紅框位置：在 Word 範本上把規則抓到的位置（填寫格整格，或段落中的那幾個字）塗上獨一的底色，用 Word 匯出 PDF，
讀回底色的範圍（aieip/tools/field_marks.py）。不靠文字比對，紅框就是規則認定的填寫位置。
畫面：同一份 Word 範本當場用 Word 原樣匯出的 PDF（存在輸出資料夾的 pdf/），並確認塗色版的版面和它相同（每個字差不到 1pt）。
需要 Windows 與 Word。

實驗二（找漏掉的欄位）：每一頁整頁畫面問「這一頁有哪些要填寫的欄位」，依標籤和標準答案比對。
參數：qwen3.5:4b、temperature 0、seed 0、think false、num_ctx 8192（圖片約 1,100 tokens）。
"""
from __future__ import annotations

import argparse
import base64
import datetime
import io
import json
import sys
import time
import urllib.request
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path

import pdfplumber
from PIL import ImageDraw

from aieip.core.config import section
from aieip.core.detect import detect_rules
from aieip.core.parsers import parse
from aieip.core.schema import build_schema
from aieip.tools.evaluate import find_goldens, items_from_fields, match, norm_label
from aieip.tools.experiment import (
    _EXTRA,
    KINDS,
    TYPE_ZH,
    YN,
    Scorer,
    _pct,
    build_questions,
    obj,
    single_prompt,
)
from aieip.tools.field_marks import export_pdf, locate_all

ROOT = Path(__file__).resolve().parents[2]
MODEL = "qwen3.5:4b"
CONDITIONS = {"text": "只給文字", "image": "只給畫面", "both": "文字＋畫面"}
METHOD_OF = {"keep": "binary", "multiple": "formatted", "type": "formatted"}
NUM_CTX = 8192
NUM_PREDICT = 1024
PAGE_PX = 1300            # 整頁圖片的高度（px）；附近畫面用同樣的解析度
CROP_ABOVE, CROP_BELOW = 60, 140     # 附近畫面：紅框上方、下方各多少 pt


# ================================================================ 範本畫面與位置

class PdfText:
    def __init__(self, path: Path):
        self.path = path
        self.pdf = pdfplumber.open(path)


def render(pdf: PdfText, loc: dict, kind: str):
    """kind：page 整頁、crop 附近（整頁寬、紅框上下各一段）。"""
    page = pdf.pdf.pages[loc["page"]]
    scale = PAGE_PX / page.height
    im = page.to_image(resolution=72 * scale).original.convert("RGB")
    x0, top, x1, bottom = loc["box"]
    d = ImageDraw.Draw(im)
    d.rectangle([(x0 - 3) * scale, (top - 3) * scale, (x1 + 3) * scale, (bottom + 3) * scale],
                outline=(230, 0, 0), width=3)
    if kind == "crop":
        y0 = max(0, (top - CROP_ABOVE) * scale)
        y1 = min(im.height, (bottom + CROP_BELOW) * scale)
        im = im.crop((0, int(y0), im.width, int(y1)))
    return im


def b64(im) -> str:
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("ascii")


# ================================================================ 呼叫模型

def chat(endpoint: str, prompt: str, schema: dict, image: str | None = None, num_predict: int = NUM_PREDICT) -> dict:
    msg = {"role": "user", "content": prompt}
    if image:
        msg["images"] = [image]
    body = {"model": MODEL, "stream": False, "think": False, "keep_alive": "10m", "format": schema,
            "messages": [msg],
            "options": {"temperature": 0, "seed": 0, "num_ctx": NUM_CTX, "num_predict": num_predict}}
    req = urllib.request.Request(endpoint + "/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
    t = time.perf_counter()
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.loads(r.read())
    return {"content": d["message"]["content"], "tokens_in": d.get("prompt_eval_count"),
            "tokens_out": d.get("eval_count"), "seconds": round(time.perf_counter() - t, 3)}


def _load(content: str):
    try:
        out = json.loads(content)
    except ValueError:
        return None
    return out if isinstance(out, dict) else None


# ================================================================ 實驗一：判斷題

def _loc_key(q: dict) -> tuple:
    return (*q["key"][:4], tuple(q["span"]) if q.get("span") else None)


def build(pdf_dir: Path, img_dir: Path) -> tuple[list[dict], dict[str, PdfText], dict]:
    """題目與紅框位置（Word 塗色 → 匯出 PDF → 讀回範圍）；每份範本原樣匯出到 pdf_dir。"""
    questions = build_questions()          # 保留全部題目：計分以題目編號（在清單中的位置）對應
    pdf_dir.mkdir(parents=True, exist_ok=True)
    pdfs: dict[str, PdfText] = {}
    bad_layout = []
    asked = [q for q in questions if q["kind"] in METHOD_OF]
    for q in questions:
        q["loc"] = None
    for g in find_goldens():
        clean = pdf_dir / f"{g.name}.pdf"
        qs = [q for q in asked if q["doc"] == g.name]
        if not qs:
            export_pdf(Path(g.template).resolve(), clean.resolve())
            pdfs[g.name] = PdfText(clean)
            continue
        keys = list(dict.fromkeys(_loc_key(q) for q in qs))
        locs = [dict(zip(("block", "row", "col", "paragraph", "span"), k)) for k in keys]
        found, same = locate_all(g.template, locs, clean)
        pdfs[g.name] = PdfText(clean)
        if not same:                       # 塗色改變了版面，紅框會偏掉：這份範本的題目不問
            bad_layout.append(g.name)
            continue
        for q in qs:
            hit = found.get(keys.index(_loc_key(q)))
            if hit:
                q["loc"] = {"page": hit[0], "box": hit[1], "anchor": q["label"]}
    for q in questions:
        if q["loc"]:
            render(pdfs[q["doc"]], q["loc"], "crop").save(img_dir / f"q{q['id']:03d}.jpg", quality=85)
        else:
            q["scored"] = False            # 沒有畫面的題目三種給法都不問，也不計分
    stats = {"bad_layout": bad_layout,
             "unlocated": [f"{q['doc']}「{q['label']}」" for q in asked if q["doc"] in pdfs and not q["loc"]]}
    return questions, pdfs, stats


REASON_SCHEMA = {"type": "string"}


def with_reason(prompt: str, schema: dict, order: str | None) -> tuple[str, dict]:
    """要求模型給理由。order：after 先答再說理由（答案和不給理由時最接近）、before 先寫理由再答（先想再答）。
    JSON 的欄位順序就是模型產生的順序（Ollama 依 schema 的 properties 順序輸出）。"""
    if not order:
        return prompt, schema
    prompt = prompt.replace("只回答 yes 或 no。", "以 JSON 回答：answer（yes 或 no）。", 1)
    head = "以 JSON 回答："
    i = prompt.find(head)
    j = prompt.find("。\n", i) if "。\n" in prompt[i:] else prompt.rfind("。")
    items = prompt[i + len(head):j]
    reason = "reason（判斷的理由，一兩句，繁體中文）"
    items = f"{reason}、{items}" if order == "before" else f"{items}、{reason}"
    prompt = prompt[:i] + head + items + prompt[j:]
    props = dict(schema["properties"])
    props = {"reason": REASON_SCHEMA, **props} if order == "before" else {**props, "reason": REASON_SCHEMA}
    return prompt, obj(props)


SEEN = "seen（紅框裡面和緊鄰紅框的地方看到什麼，照畫面描述，繁體中文）"
REASON = "reason（判斷的理由，一兩句，繁體中文）"


def image_only_prompt(q: dict) -> tuple[str, dict]:
    """只給畫面：不給解析器整理的文字（標籤、所在文字、鄰格）。複選題給選項名稱，型別題給規則推斷的型別。"""
    kind = q["kind"]
    lead = "附圖是表單範本的一部分，紅框標出其中一個位置。"
    if kind == "keep":
        ask, desc, props = "這個位置是要讓人填寫的地方嗎？", "", {}
    elif kind == "multiple":
        opts = "".join(f"「{o}」" for o in q["options"])
        ask = f"紅框是一題選擇題的位置，選項有{opts}。這些選項可以同時勾選多個嗎？"
        desc, props = _EXTRA[kind]
    else:
        ask = f"這個位置要填的是{TYPE_ZH[q['rule_type']]}嗎？"
        desc, props = _EXTRA[kind]
    items = "、".join(x for x in (SEEN, REASON, "answer（yes 或 no）", desc) if x)
    return f"{lead}{ask}以 JSON 回答：{items}。", obj({"seen": REASON_SCHEMA, "reason": REASON_SCHEMA,
                                                    "answer": YN, **props})


def condition_prompt(q: dict, cond: str) -> tuple[str, dict]:
    """三種給法的提示詞與 JSON Schema；都先寫理由再回答，有畫面的先描述看到什麼。"""
    if cond == "image":
        return image_only_prompt(q)
    prompt, schema = with_reason(*single_prompt(q, METHOD_OF[q["kind"]]), "before")
    if cond == "text":
        return prompt, schema
    prompt = prompt.replace("以 JSON 回答：", f"以 JSON 回答：{SEEN}、", 1)
    return (f"附圖是表單範本的一部分，紅框標出「{q['label']}」的位置。\n{prompt}",
            obj({"seen": REASON_SCHEMA, **schema["properties"]}))


def run_questions(questions: list[dict], pdfs: dict[str, PdfText], endpoint: str) -> tuple[list, list]:
    requests, answers = [], []
    for kind in METHOD_OF:
        qs = [q for q in questions if q["kind"] == kind and q["loc"]]
        for cond in CONDITIONS:
            for q in qs:
                prompt, schema = condition_prompt(q, cond)
                image = None if cond == "text" else b64(render(pdfs[q["doc"]], q["loc"], "crop"))
                r = chat(endpoint, prompt, schema, image)
                requests.append({"kind": kind, "condition": cond, "q": q["id"], "prompt": prompt, **r})
                answers.append({"model": MODEL, "method": cond, "q": q["id"], "out": _load(r["content"])})
            print(f"{KINDS[kind]}・{CONDITIONS[cond]} 完成（{len(qs)} 題）", file=sys.stderr, flush=True)
    return requests, answers


# ================================================================ 實驗二：找漏掉的欄位

FIND_PROMPT = ("附圖是一張表單範本的其中一頁。列出這一頁所有要讓人填寫的欄位（填寫格、底線、勾選框、簽名處），"
               "以 JSON 回答 fields，每一項：label（欄位旁邊印的標籤文字，照原文）。"
               "只列要填寫的位置，不要列標題、說明文字或已經印好的內容。")
FIND_SCHEMA = obj({"fields": {"type": "array", "items": obj({"label": {"type": "string"}})}})
FIND_REASON_PROMPT = FIND_PROMPT.replace("label（欄位旁邊印的標籤文字，照原文）。",
                                         "label（欄位旁邊印的標籤文字，照原文）、reason（為什麼這裡是要填寫的，一句，繁體中文）。")
FIND_REASON_SCHEMA = obj({"fields": {"type": "array", "items": obj({"label": {"type": "string"},
                                                                    "reason": REASON_SCHEMA})}})


def run_find(pdfs: dict[str, PdfText], endpoint: str, reason: bool = False) -> list[dict]:
    out = []
    prompt, schema = (FIND_REASON_PROMPT, FIND_REASON_SCHEMA) if reason else (FIND_PROMPT, FIND_SCHEMA)
    for name, pdf in pdfs.items():
        for pno, page in enumerate(pdf.pdf.pages):
            im = page.to_image(resolution=72 * PAGE_PX / page.height).original.convert("RGB")
            r = chat(endpoint, prompt, schema, b64(im), num_predict=6144 if reason else 3072)
            got = _load(r["content"]) or {}
            fields = [f for f in got.get("fields", []) if isinstance(f, dict) and str(f.get("label", "")).strip()]
            labels = [str(f["label"]).strip() for f in fields]
            out.append({"doc": name, "page": pno, "labels": labels, "raw": r["content"],
                        "reasons": [str(f.get("reason", "")).strip() for f in fields] if reason else None,
                        "seconds": r["seconds"], "tokens_in": r["tokens_in"], "tokens_out": r["tokens_out"]})
        print(f"找欄位：{name} 完成", file=sys.stderr, flush=True)
    return out


def _sim(a: str, b: str) -> float:
    last = norm_label(b.split("－")[-1])          # 先拆「－」再正規化（norm_label 會去掉「－」）
    a, b = norm_label(a), norm_label(b)
    if not a or not b:
        return 0.0
    if a in (b, last):
        return 1.0
    return max(SequenceMatcher(None, a, b).ratio(), SequenceMatcher(None, a, last).ratio())


def score_find(found: list[dict], threshold: float = 0.75) -> dict:
    """依標籤一對一配對（相似度高者優先）。missed_by_rules：只用規則時漏抓（含低信心也沒有）的標準答案欄位。"""
    res = {}
    goldens = {g.name: g for g in find_goldens()}
    for name in sorted({f["doc"] for f in found}):
        g = goldens[name]
        doc = parse(g.template)
        preds = items_from_fields(doc, build_schema(name, doc, detect_rules(doc)).fields)
        pairs, _ = match(g.items, preds)
        missed = {id(p.gold) for p in pairs if p.pred is None}
        labels = [x for f in found if f["doc"] == name for x in f["labels"]]
        cand = sorted(((_sim(v, gi.path_label.replace("／", "－")), vi, gi_i) for vi, v in enumerate(labels)
                       for gi_i, gi in enumerate(g.items)), reverse=True)
        used_v, used_g, pairs_vg = set(), set(), []
        for s, vi, gi_i in cand:
            if s < threshold:
                break
            if vi in used_v or gi_i in used_g:
                continue
            used_v.add(vi)
            used_g.add(gi_i)
            pairs_vg.append((labels[vi], g.items[gi_i].label))
        missed_items = [gi for gi in g.items if id(gi) in missed]
        res[name] = {
            "gold": len(g.items), "vlm": len(labels), "matched": len(pairs_vg),
            "extra": [labels[i] for i in range(len(labels)) if i not in used_v],
            "missed_by_rules": [gi.label for gi in missed_items],
            "found_missed": [gi.label for i, gi in enumerate(g.items) if i in used_g and id(gi) in missed],
        }
    return res


# ================================================================ 計分與報告

def write_results(out_dir: Path, questions: list[dict], answers: list[dict], requests: list[dict],
                  found: list[dict], stats: dict) -> str:
    sc = Scorer(questions, answers)
    asked = [q for q in questions if q.get("loc")]
    lines = ["# VLM 實驗計分表", "",
             f"由 `python -m aieip.tools.vlm_experiment --score-only {out_dir.relative_to(ROOT).as_posix()}` 產生。"
             f"模型 {MODEL}。", "",
             f"- 畫面和 Word 塗色版版面不同的範本（題目不問）：{'、'.join(stats.get('bad_layout', [])) or '無'}",
             f"- 讀不到紅框位置的題目（三種給法都不問）：{len(stats['unlocated'])} 題"
             + (f"（{'、'.join(stats['unlocated'])}）" if stats["unlocated"] else ""), "",
             "給法：只給文字＝現行程式的提示詞；只給畫面＝附近畫面＋紅框，不給解析器整理的文字；文字＋畫面＝兩者都給。"
             "三種都先寫理由再回答。", "",
             "「套用後」：這一類照各給法的回答，其他類照「只給文字」的回答；改對、改錯、多抓是和「這一類不問 AI」相比。", ""]
    secs: dict[tuple, float] = defaultdict(float)
    toks: dict[tuple, list] = defaultdict(list)
    for r in requests:
        secs[(r["kind"], r["condition"])] += r["seconds"]
        toks[(r["kind"], r["condition"])].append(r["tokens_in"] or 0)
    text_ans = {k: sc.ans.get((k, MODEL, "text"), {}) for k in METHOD_OF}
    for kind in METHOD_OF:
        qs = [q for q in asked if q["kind"] == kind and q["scored"]]
        if not qs:
            continue
        lines += [f"## {KINDS[kind]}", "",
                  f"題目 {len(qs)} 題。" + (
                      f"標準答案 yes {sum(q['gold'] == 'yes' for q in qs)} 題、no {sum(q['gold'] == 'no' for q in qs)} 題。"
                      if kind != "type" else f"規則型別錯 {sum(q['rule_type'] != q['gold'] for q in qs)} 個。"), ""]
        base = sc.applied({**text_ans, kind: None, "matrix": None})
        head = {"keep": "| 給法 | 答對 | 刪錯 | 留錯 |",
                "multiple": "| 給法 | 答對 | 改對 | 改錯 |",
                "type": "| 給法 | 抓到規則錯 | 誤報 | 套用後答對 | 改對 | 改錯 |"}[kind]
        tail = " 無回答 | 套用後 precision／recall | 型別 | 選項／複選／子欄位 | 改對 | 改錯 | 多抓 | 平均 tokens | 時間 |"
        lines += [head + tail, "|" + "---|" * (head.count("|") - 1 + tail.count("|"))]
        lines.append(f"| 這一類不問 AI |" + " — |" * (head.count("|") - 2) + " — | "
                     f"{_pct(base.precision)} / {_pct(base.recall)} | {_pct(base.type_acc)} | {_pct(base.attr_acc)} |"
                     " — | — | — | — | — |")
        wrong_lines = []
        for cond, cname in CONDITIONS.items():
            got = sc.ans.get((kind, MODEL, cond), {})
            if not got:
                continue
            s = sc.question_stats(kind, got)
            ap = sc.applied({**text_ans, kind: got, "matrix": None})
            fixed, broken, extra = sc.changes(base, ap)
            n = s["n"]
            if kind == "keep":
                mid = f"{s['ok']}/{n} | {s['del_wrong']} | {s['keep_wrong']} |"
            elif kind == "multiple":
                mid = f"{s['ok']}/{n} | {s['fixed']} | {s['broken']} |"
            else:
                rw = s["rule_wrong"]
                mid = f"{s['caught']}/{rw} | {s['false_alarm']}/{n - rw} | {s['ok_after']}/{n} | {s['fixed']} | {s['broken']} |"
            t = toks[(kind, cond)]
            lines.append(f"| {cname} | {mid} {s['none']} | {_pct(ap.precision)} / {_pct(ap.recall)} | "
                         f"{_pct(ap.type_acc)} | {_pct(ap.attr_acc)} | {fixed} | {broken} | +{extra} | "
                         f"{sum(t) / max(len(t), 1):.0f} | {secs[(kind, cond)]:.0f} 秒 |")
            if s["wrong"]:
                wrong_lines.append(f"- {cname}：")
                wrong_lines += [f"  - {w}" for w in s["wrong"]]
        lines += ["", "<details><summary>答錯的題目</summary>", "", *wrong_lines, "", "</details>", ""]

    if found:
        fs = score_find(found)
        lines += ["## 找漏掉的欄位（整頁畫面，列出所有要填寫的欄位）", "",
                  "依標籤和標準答案一對一配對（相似度 ≥ 0.75，或等於標準答案標籤的最後一段）。"
                  "「規則漏抓」：只用規則時，含低信心也沒有偵測到的標準答案欄位。", "",
                  "| 範本 | 標準答案 | VLM 列出 | 對到 | 多出 | 規則漏抓 | VLM 找到其中 |", "|---|---|---|---|---|---|---|"]
        tot = defaultdict(int)
        for name, r in fs.items():
            lines.append(f"| {name} | {r['gold']} | {r['vlm']} | {r['matched']} | {len(r['extra'])} | "
                         f"{len(r['missed_by_rules'])} | {len(r['found_missed'])} |")
            for k in ("gold", "vlm", "matched"):
                tot[k] += r[k]
            tot["extra"] += len(r["extra"])
            tot["missed"] += len(r["missed_by_rules"])
            tot["found"] += len(r["found_missed"])
        lines += [f"| **合計** | {tot['gold']} | {tot['vlm']} | {tot['matched']} | {tot['extra']} | "
                  f"{tot['missed']} | {tot['found']} |", "",
                  f"時間：{sum(f['seconds'] for f in found):.0f} 秒（{len(found)} 頁）。", "",
                  "<details><summary>每份範本的明細</summary>", ""]
        for name, r in fs.items():
            lines += [f"- {name}",
                      f"  - 規則漏抓：{'、'.join(r['missed_by_rules']) or '無'}",
                      f"  - VLM 找到其中：{'、'.join(r['found_missed']) or '無'}",
                      f"  - VLM 多出：{'、'.join(r['extra']) or '無'}"]
        lines += ["", "</details>", ""]
    text = "\n".join(lines)
    (out_dir / "results.md").write_text(text, encoding="utf-8", newline="\n")
    return text


# ================================================================ 主程式

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="VLM 實驗：只給文字、只給畫面、文字＋畫面")
    ap.add_argument("--out", type=Path, help="輸出資料夾，預設 docs/experiments/<今天日期>-vlm")
    ap.add_argument("--skip-find", action="store_true", help="不跑實驗二（找漏掉的欄位）")
    ap.add_argument("--score-only", type=Path, metavar="DIR", help="不呼叫模型，只重新計分 DIR 裡的結果")
    args = ap.parse_args(argv)
    if args.score_only:
        d = args.score_only.resolve()
        load = lambda n: json.loads((d / n).read_text(encoding="utf-8"))  # noqa: E731
        found = load("found.json") if (d / "found.json").exists() else []
        print(write_results(d, load("questions.json"), load("answers.json"), load("requests.json"), found,
                            load("stats.json")))
        return 0
    out_dir = (args.out or ROOT / "docs" / "experiments" / f"{datetime.date.today().isoformat()}-vlm").resolve()
    img_dir = out_dir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    endpoint = section("llm").get("endpoint", "http://127.0.0.1:11434").rstrip("/")
    questions, pdfs, stats = build(out_dir / "pdf", img_dir)
    dump = lambda n, x: (out_dir / n).write_text(json.dumps(x, ensure_ascii=False, indent=1),  # noqa: E731
                                                 encoding="utf-8", newline="\n")
    dump("questions.json", questions)
    dump("stats.json", stats)
    chat(endpoint, "hi", obj({"answer": {"type": "string"}}))        # 先載入模型，不計時間
    requests, answers = run_questions(questions, pdfs, endpoint)
    dump("requests.json", requests)
    dump("answers.json", answers)
    found = [] if args.skip_find else run_find(pdfs, endpoint, reason=True)
    dump("found.json", found)
    print(write_results(out_dir, questions, answers, requests, found, stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
