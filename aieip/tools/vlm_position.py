"""VLM 看得懂相對位置嗎：在範本畫面上用不同顏色的框標出一個填寫格、它的標籤和附近幾格文字，問模型三件事。

用法：
    python -m aieip.tools.vlm_position              # 20 組，結果寫到 docs/experiments/<今天日期>-vlm-position/
    python -m aieip.tools.vlm_position --n 10
    python -m aieip.tools.vlm_position --model qwen3.5:9b --reuse docs/experiments/<日期>-vlm-position
                                                    # 換模型、用同一批題目和圖，結果寫到該資料夾的 <模型名>/

每組：
    紅框   要填寫的格子（標準答案中的欄位，規則以左邊或上面一格為標籤）
    其他色 標籤那一格，以及填寫格附近 2 格有字的格子；顏色隨機分配，標籤不固定是哪個顏色
三種問題（都不給任何文字線索，只給畫面）：
    讀字   每個彩色框裡寫什麼：確認模型看得清楚，後面答錯不是因為沒看清楚
    方向   某個彩色框在紅框的哪個方向（左、右、上、下）：只問方向明確的框（另一軸有重疊）
    對應   紅框要填的內容，標籤是哪個顏色框裡的文字
框的位置：在 Word 範本上把各格塗上獨一的底色，用 Word 匯出 PDF 讀回（aieip/tools/field_marks.py）。
參數同 aieip/tools/vlm_experiment.py（qwen3.5:4b、temperature 0、seed 0、think false、num_ctx 8192）。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import random
import sys
from difflib import SequenceMatcher
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw

from aieip.core.config import section
from aieip.core.detect import detect_rules
from aieip.core.ir import Table
from aieip.core.parsers import parse
from aieip.tools import vlm_experiment as V
from aieip.tools.evaluate import find_goldens, match, norm_label
from aieip.tools.experiment import _items, obj
from aieip.tools.field_marks import loc_dict, locate_all
from aieip.tools.vlm_experiment import PAGE_PX, PdfText, _load, b64, chat

ROOT = Path(__file__).resolve().parents[2]
RED = ("紅", (230, 0, 0))
COLORS = [("藍", (0, 80, 255)), ("綠", (0, 160, 0)), ("橘", (255, 140, 0)), ("紫", (150, 0, 200))]
DIRS = ["左", "右", "上", "下"]
REASON = {"type": "string"}
MIN_SIZE = 8                   # 填寫格的寬、高至少幾 pt
MARGIN = 40                    # 畫面範圍：所有框外圍再多幾 pt


def _text(c) -> str:
    return " ".join(c.text.split())


def _loc(block, row=None, col=None, paragraph=None, span=None) -> dict:
    return {"block": block, "row": row, "col": col, "paragraph": paragraph, "span": list(span) if span else None}


def _old(doc, loc) -> SimpleNamespace:
    """文件樹路徑 → 區塊、列、欄、格內段落（Document.blocks 的索引；巢狀表格時 block 為 None）。"""
    d = loc_dict(doc, loc) or {"block": None, "row": None, "col": None, "paragraph": None}
    return SimpleNamespace(**{k: d[k] for k in ("block", "row", "col", "paragraph")}, span=loc.span)


def _para_text(doc, L) -> str | None:
    b = doc.blocks[L.block]
    if isinstance(b, Table):
        c = b.cell_at(L.row, L.col)
        return c.paragraphs[L.paragraph] if c and L.paragraph is not None and L.paragraph < len(c.paragraphs) else None
    return b.text


def candidates() -> list[dict]:
    """標準答案中的欄位，分兩種：
    表格：規則以左邊或上面一格為標籤、填寫格本身空白；附近有字的格子當干擾框。
    行內：同一段裡「標籤＋底線」，標籤是緊鄰底線前面的文字；同一段或上下段其他欄位的標籤當干擾框。
    每組：field、label、near 都是 (位置, 文字)。"""
    out = []
    for g in find_goldens():
        doc = parse(g.template)
        cands = detect_rules(doc)
        preds = _items(cands)
        pairs, _ = match(g.items, preds)
        gold_of = {id(p.pred): p.gold for p in pairs if p.pred is not None}
        inline = []                 # 行內欄位的標籤：(段落位置, 標籤區段, 標籤文字)
        for c in cands:
            L = _old(doc, c.location)
            if L.block is None or not L.span or L.span[1] <= L.span[0] or not c.anchor:
                continue
            pt = _para_text(doc, L)
            lab = c.anchor.label_text.strip()
            i = pt.rfind(lab, 0, L.span[0]) if pt and lab else -1
            if i >= 0:
                inline.append(((L.block, L.row, L.col, L.paragraph), (i, i + len(lab)), lab))
        for c, it in zip(cands, preds):
            L = _old(doc, c.location)
            gi = gold_of.get(id(it))
            if gi is None or L.block is None or not c.anchor:
                continue
            base = {"doc": g.name, "template": g.template, "gold_label": gi.label}
            t = doc.blocks[L.block]
            if L.span:
                key = (L.block, L.row, L.col, L.paragraph)
                mine = [x for x in inline if x[0] == key and x[1][1] <= L.span[0]
                        and x[2] == c.anchor.label_text.strip()]
                me = max(mine, key=lambda x: x[1][0]) if mine else None      # 緊鄰底線前面的那一個
                pt = _para_text(doc, L)
                if me is None or not pt:
                    continue
                def dist(x, key=key, me=me):
                    same = x[0] == key
                    return (0 if same else 1 + abs((x[0][3] or 0) - (key[3] or 0)) + abs(x[0][0] - key[0]),
                            abs(x[1][0] - me[1][0]))
                others = sorted((x for x in inline if x is not me and x[2] != me[2]
                                 and (x[0][:3] == key[:3] or (key[1] is None and x[0][1] is None
                                                              and abs(x[0][0] - key[0]) <= 1))), key=dist)
                if len(others) < 2:
                    continue
                out.append({**base, "field": (_loc(*key, span=L.span), pt[L.span[0]:L.span[1]]),
                            "label": (_loc(*key, span=me[1]), me[2]),
                            "near": [(_loc(*x[0], span=x[1]), x[2]) for x in others[:4]]})
                continue
            if (L.row is None or L.paragraph is not None or c.anchor.direction not in ("right", "below")
                    or not isinstance(t, Table)):
                continue
            f = t.cell_at(L.row, L.col)
            if f is None or _text(f):
                continue
            lab = t.left_of(f) if c.anchor.direction == "right" else t.above(f)
            if lab is None or not _text(lab):
                continue
            near = []
            for n in (t.right_of(f), t.below(f), t.above(f), t.left_of(f), t.right_of(lab), t.below(lab),
                      t.above(lab), t.left_of(lab)):
                if n is not None and n is not lab and n is not f and _text(n) and all(n is not m for m in near):
                    near.append(n)
            if len(near) < 2:
                continue
            cell = lambda x, b=L.block: (_loc(b, x.row, x.col), _text(x))  # noqa: E731
            out.append({**base, "field": cell(f), "label": cell(lab), "near": [cell(x) for x in near[:4]]})
    return out


def direction(b, f) -> str | None:
    """b 在 f 的哪個方向；另一軸要有重疊（方向明確）才算，否則 None。"""
    ov_x = min(b[2], f[2]) - max(b[0], f[0]) > 2
    ov_y = min(b[3], f[3]) - max(b[1], f[1]) > 2
    if ov_y and b[2] <= f[0] + 2:
        return "左"
    if ov_y and b[0] >= f[2] - 2:
        return "右"
    if ov_x and b[3] <= f[1] + 2:
        return "上"
    if ov_x and b[1] >= f[3] - 2:
        return "下"
    return None


def draw(pdf: PdfText, page: int, boxes: list[tuple[str, tuple, list]]):
    """boxes：(顏色名, RGB, [x0, top, x1, bottom])。整頁寬、上下包住所有框。"""
    pg = pdf.pdf.pages[page]
    s = PAGE_PX / pg.height
    im = pg.to_image(resolution=72 * s).original.convert("RGB")
    d = ImageDraw.Draw(im)
    for _, rgb, (x0, top, x1, bottom) in boxes:
        d.rectangle([(x0 - 2) * s, (top - 2) * s, (x1 + 2) * s, (bottom + 2) * s], outline=rgb, width=4)
    y0 = max(0, min(b[2][1] for b in boxes) - MARGIN) * s
    y1 = min(pg.height, max(b[2][3] for b in boxes) + MARGIN) * s
    return im.crop((0, int(y0), im.width, int(y1)))


def build(n: int, out_dir: Path, seed: int = 0) -> list[dict]:
    """選 n 組（各範本輪流取），定位、畫框。"""
    rng = random.Random(seed)
    by_doc: dict[str, list] = {}
    for c in candidates():
        by_doc.setdefault(c["doc"], []).append(c)
    for v in by_doc.values():
        rng.shuffle(v)
    picked, docs = [], sorted(by_doc)          # 各範本輪流取；多取幾組備用（有些定位不到）
    while len(picked) < n + 10 and any(by_doc.values()):
        for d in docs:
            if by_doc[d] and len(picked) < n + 10:
                picked.append(by_doc[d].pop())
    order = {id(c): k for k, c in enumerate(picked)}
    pending = []
    (out_dir / "images").mkdir(parents=True, exist_ok=True)
    (out_dir / "pdf").mkdir(exist_ok=True)
    samples = []
    for name in sorted({c["doc"] for c in picked}):
        grp = [c for c in picked if c["doc"] == name]
        locs, idx = [], []
        for c in grp:
            parts = [c["field"], c["label"], *c["near"]]
            idx.append(list(range(len(locs), len(locs) + len(parts))))
            locs += [x[0] for x in parts]
        clean = out_dir / "pdf" / f"{name}.pdf"
        found, same = locate_all(grp[0]["template"], locs, clean, fallback=False)
        if not same:
            print(f"{name}：塗色後版面改變，略過", file=sys.stderr)
            continue
        pdf = PdfText(clean)
        for c, ii in zip(grp, idx):
            if any(i not in found for i in ii[:2]):
                continue
            page, fbox = found[ii[0]]
            if found[ii[1]][0] != page or fbox[2] - fbox[0] < MIN_SIZE or fbox[3] - fbox[1] < MIN_SIZE:
                continue                   # 標籤在別頁，或填寫格太小看不出紅框
            # 干擾框：同一頁、讀得到位置，方向明確的優先，取 2 個
            near = [(found[i][1], t) for i, (_, t) in zip(ii[2:], c["near"]) if i in found and found[i][0] == page]
            near.sort(key=lambda x: direction(x[0], fbox) is None)
            if len(near) < 2:
                continue
            parts = [(found[ii[1]][1], c["label"][1], True)] + [(bx, t, False) for bx, t in near[:2]]
            pending.append((order[id(c)], pdf, parts, {
                "doc": name, "gold_label": c["gold_label"], "page": page, "field_box": fbox,
                "inline": bool(c["field"][0]["span"])}))
    for sid, (_, pdf, parts, s) in enumerate(sorted(pending, key=lambda x: x[0])[:n]):
        # 標籤的顏色四色輪流，其他兩框隨機；框的列出順序打亂（避免模型偏好某個顏色或第一個選項）
        lab_col = COLORS[sid % len(COLORS)]
        cols = [lab_col, *rng.sample([c for c in COLORS if c != lab_col], 2)]
        boxes = [{"color": col[0], "rgb": col[1], "box": bx, "text": " ".join(t.split()), "is_label": lab,
                  "dir": direction(bx, s["field_box"])} for col, (bx, t, lab) in zip(cols, parts)]
        rng.shuffle(boxes)
        im = draw(pdf, s["page"], [(*RED, s["field_box"])] + [(b["color"], b["rgb"], b["box"]) for b in boxes])
        im.save(out_dir / "images" / f"s{sid:02d}.jpg", quality=88)
        samples.append({"id": sid, **s, "boxes": [{k: v for k, v in b.items() if k != "rgb"} for b in boxes]})
    return samples


LEAD = "附圖是表單範本的一部分，上面畫了幾個不同顏色的框。"


def prompts(s: dict) -> list[tuple[str, str, dict, str | None]]:
    """(題型, 提示詞, JSON Schema, 標準答案)。"""
    cols = [b["color"] for b in s["boxes"]]
    names = "、".join(f"{c}框" for c in cols)
    out = [("read", f"{LEAD}照畫面寫出{names}裡面各寫了什麼字（框裡沒有字就寫空字串）。以 JSON 回答，每個顏色一個欄位。",
            obj({c: {"type": "string"} for c in cols}), None)]
    for b in s["boxes"]:
        if b["dir"]:
            out.append(("dir", f"{LEAD}{b['color']}框在紅框的哪個方向？以 JSON 回答：reason（判斷的理由，一兩句，繁體中文）、"
                               f"answer（左、右、上、下 其中之一）。",
                        obj({"reason": REASON, "answer": {"type": "string", "enum": DIRS}}), b["dir"]))
    label = next(b["color"] for b in s["boxes"] if b["is_label"])
    out.append(("assoc", f"{LEAD}紅框是要讓人填寫的位置。紅框要填的內容，標籤（說明要填什麼的文字）是{names}其中哪一個框裡的文字？"
                         f"以 JSON 回答：reason（判斷的理由，一兩句，繁體中文）、answer（{'、'.join(cols)} 其中之一）。",
                obj({"reason": REASON, "answer": {"type": "string", "enum": cols}}), label))
    return out


def _read_ok(got: str, want: str) -> bool:
    a, b = norm_label(got or ""), norm_label(want)
    return bool(b) and (a == b or SequenceMatcher(None, a, b).ratio() >= 0.8)


def run(samples: list[dict], img_dir: Path, endpoint: str) -> list[dict]:
    rows = []
    chat(endpoint, "hi", obj({"answer": {"type": "string"}}))          # 先載入模型
    for s in samples:
        img = b64(Image.open(img_dir / f"s{s['id']:02d}.jpg"))
        for kind, prompt, schema, gold in prompts(s):
            r = chat(endpoint, prompt, schema, img)
            out = _load(r["content"]) or {}
            if kind == "read":
                ok = {b["color"]: _read_ok(str(out.get(b["color"], "")), b["text"]) for b in s["boxes"]}
            else:
                ok = out.get("answer") == gold
            rows.append({"model": V.MODEL, "sample": s["id"], "kind": kind, "prompt": prompt, "gold": gold, "out": out, "ok": ok,
                         "raw": r["content"], "seconds": r["seconds"], "tokens_in": r["tokens_in"]})
        print(f"第 {s['id'] + 1}/{len(samples)} 組完成", file=sys.stderr, flush=True)
    return rows


def report(samples: list[dict], rows: list[dict], out_dir: Path, img_rel: str = "images") -> str:
    read = [v for r in rows if r["kind"] == "read" for v in r["ok"].values()]
    read_label = [r["ok"][next(b["color"] for b in samples[r["sample"]]["boxes"] if b["is_label"])]
                  for r in rows if r["kind"] == "read"]
    dirs = [r for r in rows if r["kind"] == "dir"]
    assoc = [r for r in rows if r["kind"] == "assoc"]
    by_dir = {d: [r["ok"] for r in dirs if r["gold"] == d] for d in DIRS}
    label_dir = {"左": [], "上": []}
    for r in assoc:
        lab = next(b for b in samples[r["sample"]]["boxes"] if b["is_label"])
        if lab["dir"] in label_dir:
            label_dir[lab["dir"]].append(r["ok"])
    f = lambda xs: f"{sum(xs)}/{len(xs)}"  # noqa: E731
    lines = ["# VLM 相對位置測試", "",
             f"由 `python -m aieip.tools.vlm_position` 產生。模型 {V.MODEL}，{len(samples)} 組，"
             f"範本 {len({s['doc'] for s in samples})} 份。只給畫面，不給任何文字線索。", "",
             "| 問題 | 答對 |", "|---|---|",
             f"| 讀字（每個彩色框裡的字） | {f(read)} |",
             f"| 讀字（其中標籤那一框） | {f(read_label)} |",
             f"| 方向（彩色框在紅框的哪邊） | {f([r['ok'] for r in dirs])} |",
             *[f"| 　方向是「{d}」 | {f(v)} |" for d, v in by_dir.items() if v],
             f"| 對應（紅框的標籤是哪個顏色框） | {f([r['ok'] for r in assoc])} |",
             *[f"| 　標籤在{d}邊 | {f(v)} |" for d, v in label_dir.items() if v],
             f"| 對應（只算標籤那一框字讀對的組） | "
             f"{f([r['ok'] for r, rl in zip(assoc, read_label) if rl])} |", "",
             f"時間：{sum(r['seconds'] for r in rows):.0f} 秒（{len(rows)} 個請求）。", "",
             "## 每一組", ""]
    for s in samples:
        rs = [r for r in rows if r["sample"] == s["id"]]
        lines.append(f"### 第 {s['id'] + 1} 組：{s['doc']}「{s['gold_label']}」")
        lines.append("")
        lines.append(f"![]({img_rel}/s{s['id']:02d}.jpg)")
        lines.append("")
        for b in s["boxes"]:
            got = next(r for r in rs if r["kind"] == "read")["out"].get(b["color"], "")
            lines.append(f"- {b['color']}框{'（標籤）' if b['is_label'] else ''}：「{b['text'][:40]}」，"
                         f"在紅框{b['dir'] or '斜方向（不問方向）'}；讀成「{str(got)[:40]}」")
        for r in rs:
            if r["kind"] == "read":
                continue
            what = "方向" if r["kind"] == "dir" else "對應"
            lines.append(f"- {what}：{'✓' if r['ok'] else '✗'} 答「{r['out'].get('answer')}」"
                         f"（正確「{r['gold']}」）。理由：{r['out'].get('reason', '')}")
        lines.append("")
    text = "\n".join(lines)
    (out_dir / "results.md").write_text(text, encoding="utf-8", newline="\n")
    return text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="VLM 相對位置測試")
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--model", default=V.MODEL, help=f"Ollama 模型（預設 {V.MODEL}）")
    ap.add_argument("--reuse", type=Path, help="用這個資料夾已選好的題目和圖（samples.json、images/），不重新選題")
    ap.add_argument("--build-only", action="store_true", help="只選題、畫圖，不呼叫模型")
    args = ap.parse_args(argv)
    V.MODEL = args.model
    dump = lambda d, n, x: (d / n).write_text(json.dumps(x, ensure_ascii=False, indent=1),  # noqa: E731
                                              encoding="utf-8", newline="\n")
    if args.reuse:
        src = args.reuse.resolve()
        samples = json.loads((src / "samples.json").read_text(encoding="utf-8"))
        img_dir = src / "images"
        out_dir = (args.out or src / args.model.replace(":", "-")).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        img_rel = os.path.relpath(img_dir, out_dir).replace(os.sep, "/")
    else:
        out_dir = (args.out or ROOT / "docs" / "experiments"
                   / f"{datetime.date.today().isoformat()}-vlm-position").resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        samples = build(args.n, out_dir)
        dump(out_dir, "samples.json", samples)
        img_dir, img_rel = out_dir / "images", "images"
        if args.build_only:
            print(f"{len(samples)} 組", file=sys.stderr)
            return 0
    endpoint = section("llm").get("endpoint", "http://127.0.0.1:11434").rstrip("/")
    rows = run(samples, img_dir, endpoint)
    dump(out_dir, "requests.json", rows)
    print(report(samples, rows, out_dir, img_rel))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
