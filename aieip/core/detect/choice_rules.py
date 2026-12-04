"""勾選選項（I2 選擇題、I3 單一勾選框、I5 選項附帶的填寫區）：先取出整段文字，再切成題目與選項。

用於表格儲存格（整格的段落一起看）與表格外的段落。流程：

1. 切題：逐行決定是「新的一題」還是「接在上一題」。段落中間、前面有大段空白的題號（「…　G.廠商試驗目的︰」）也切開。
   - 以勾選框開頭：接在上一題（上一題已有勾選框，或上一題只是一行像題目的短文字）
   - 上一行以選項文字結尾，這一行開頭是一小段沒有冒號、問號、底線、題號的文字：
     上一個選項換行了（「□另發 / 技術通報告知」），直接接起來，不加分隔
   - 其他（含以題號開頭）：新的一題
2. 每一題：
   - 題目＝第一個框前面的文字
   - 選項＝以「和第一個框同樣字元」的框切開；不同字元的框是子選項，子題掛在主選項底下
     （「□醫療相關機構︰○醫院 ○診所」；標準答案中 94 組勾選框只有這種主／子兩層會混用字元）
   - 選項名稱在大段空白、換行、說明括號、【、底線、冒號處截斷；「否，同批號，共＿件」取逗號前
   - 選項前後的空括號、底線是附帶的填寫區（「□(　)提案單」「□其他：＿＿」）；
     選項後面的「標籤：＿＿」「標籤 #＿＿」是選項底下的填寫欄位（「□廠商︰公司名稱︰＿＿電話︰＿＿」）
   - 題內任何位置有「可複選」就是可複選
   - 沒有題目、一行一個框的（「□ 本人同意 / □ 已閱讀」）各自是單一勾選框

說明見 docs/label_relations.md 第 9 點。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from ..models import FieldCandidate, Location, Parent
from ..text_utils import BOX_MARKS, CHECK_MARKS, clean_label, is_blank, label_length

MARK_SET = set(CHECK_MARKS)
CHOICE_RULES = ("I2", "I3", "I5")
COLON = "：:︰"
QUESTION_LABEL_MAX = 30
SUB_LABEL_MAX = 12
CONTINUATION_MAX = 10
SEP = "  "                      # 接在同一題的下一行（以勾選框開頭）：前後選項以空白分隔

ENUM_HEAD_RE = re.compile(r"^[\s　]*(?:[（(]\s*[A-Za-z0-9０-９一二三四五六七八九十]{1,3}\s*[）)]"
                          r"|[一二三四五六七八九十]{1,3}[、.．]|[0-9０-９]{1,2}[、.．)）](?![0-9])"
                          r"|[A-Za-z][.．、](?![A-Za-z0-9]))")
# 段落中間的題號：前面有大段空白（「□追蹤報告…   G.廠商試驗目的︰□…」）
MID_ENUM_RE = re.compile(r"[ 　\t]{2,}(?=(?:[A-Za-z][.．、]|[（(][A-Za-z0-9一二三四五六七八九十]{1,3}[)）])[^\s\d])")
# 選項名稱的截斷處
CUT_RE = re.compile(r"\t|\n|。(?=\S)|[ ]{2,}|　|\s[（(]|\s*【|[_＿]{2,}|[（(][^（()）]*[_＿" + COLON + "]|[" + COLON + "]")
BLANK_PAREN_RE = re.compile(r"^[\s　]*[（(][\s　_＿]*[）)]")
# 選項後面的填寫欄位：「標籤：＿＿」「標籤：」（行尾或後接大段空白）「標籤 #＿＿」
INNER_RE = re.compile(r"(?:^|(?<=[\s　︰：:，,；;_＿（(]))(?P<label>[^\s　：:︰_＿#□○，,；;()（）]{1,15})[ \t　]*"
                      r"(?:[" + COLON + r"][ \t　]*(?P<blank>[_＿]{2,}|$|(?=[ \t　]{2,}))"
                      r"|#?[ \t　]*(?P<blank2>[_＿]{2,}))")
DATE_WORDS = ("年", "月", "日", "時", "分")
AMOUNT_WORDS = ("萬", "仟", "千", "佰", "百", "拾", "元")    # 「新台幣＿萬＿仟＿佰」的單位，不是欄位標籤
MULTI_RE = re.compile(r"(?<!不)(?<!不可)(可複選|得複選|複選|多選)")
NOTE_MULTILINE = "選項分布在多行，請確認是否可複選"

_CJK = r"⺀-鿿豈-﫿"
SPACED_RE = re.compile(rf"(?<![{_CJK}])(?:[{_CJK}][ 　]+)+[{_CJK}](?![{_CJK}])")


def unspace(t: str) -> str:
    """字距拉開的單字詞（「繳    回」「附    件」）去掉中間的空白。只用於取標籤，長度不保留。"""
    return SPACED_RE.sub(lambda m: re.sub(r"[ 　]", "", m.group(0)), t)


# ================================================================ 切題

class Unit:
    """一題的文字：由一行或多行接成，記得每個字原本在第幾段、第幾個字（分隔字為 None）。"""

    def __init__(self) -> None:
        self.chars: list[str] = []
        self.orig: list[tuple[int, int] | None] = []
        self.line_start: list[int] = []

    @property
    def text(self) -> str:
        return "".join(self.chars)

    def add(self, pi: int, base: int, text: str, sep: str | None) -> None:
        if self.chars and sep:
            self.chars += list(sep)
            self.orig += [None] * len(sep)
        self.line_start.append(len(self.chars))
        self.chars += list(text)
        self.orig += [(pi, base + i) for i in range(len(text))]

    def has_marks(self) -> bool:
        return any(c in MARK_SET for c in self.chars)

    def at_line_head(self, i: int) -> bool:
        ls = max(x for x in self.line_start if x <= i)
        return not self.text[ls:i].strip(" \t　\xa0")

    def ranges(self, a: int, b: int) -> dict[int, tuple[int, int]]:
        """unit 文字 [a, b) 在各段的範圍。"""
        out: dict[int, tuple[int, int]] = {}
        for i in range(a, min(b, len(self.orig))):
            if self.orig[i] is not None:
                pi, ci = self.orig[i]
                s, e = out.get(pi, (ci, ci + 1))
                out[pi] = (min(s, ci), max(e, ci + 1))
        return out


def _ends_in_option(text: str) -> bool:
    """這一行以選項文字結尾：最後一個框後面有文字，結尾不是空白、說明括號、填寫區。"""
    idx = max((i for i, c in enumerate(text) if c in MARK_SET), default=-1)
    if idx < 0:
        return False
    rest = text[idx + 1:]
    if not rest.strip() or rest != rest.rstrip():
        return False
    return not re.search(r"[（(）)_＿" + COLON + "]", rest)


def _continuation(line: str) -> bool:
    """換行後的文字是上一個選項的延續：開頭一小段沒有冒號、問號、底線、題號的文字。"""
    if ENUM_HEAD_RE.match(line) or line[:1] in (" ", "　", "\t"):
        return False
    first = next((i for i, c in enumerate(line) if c in MARK_SET), len(line))
    head = line[:first]
    return (bool(head.strip()) and label_length(head) <= CONTINUATION_MAX
            and not re.search(r"[？?_＿" + COLON + "]", head))


def _looks_like_question(t: str) -> bool:
    """沒有框的一行要像題目，才和下一行的選項接成一題：沒有大段空白或底線，以冒號、問號、括號說明結尾或很短。"""
    t = unspace(t).strip(" \t　")
    if re.search(r"[_＿]{2,}|[ ]{3,}|　{2,}|\t", t):
        return False
    return bool(re.search(r"[：:︰？?]\s*$|[（(][^（()）]*[）)]\s*$", t)) or label_length(clean_label(t)) <= 12


def build_units(paras: list[str]) -> list[Unit]:
    lines: list[tuple[int, int, str]] = []
    for pi, t in enumerate(paras):
        cuts = [0] + [m.end() for m in MID_ENUM_RE.finditer(t)] + [len(t)]
        lines += [(pi, a, t[a:b]) for a, b in zip(cuts, cuts[1:])]
    units: list[Unit] = []
    cur: Unit | None = None
    last = ""
    for pi, base, t in lines:
        if is_blank(t):
            cur, last = None, ""
            continue
        starts_mark = t.lstrip(" \t　")[:1] in MARK_SET
        if cur is not None and starts_mark and (cur.has_marks() or _looks_like_question(cur.text)):
            cur.add(pi, base, t, SEP)
        elif cur is not None and not starts_mark and _ends_in_option(last) and _continuation(t):
            cur.add(pi, base, t, "")
        else:
            cur = Unit()
            cur.add(pi, base, t, None)
            units.append(cur)
        last = t
    return units


# ================================================================ 切選項

def question_label(prefix: str, fallback: Callable[[str], str | None]) -> str | None:
    """題目：第一個框前面的文字，取最後一段（以大段空白、底線、句號切開）；
    含冒號時取最後一個冒號之後（「申請人：□…」以外）。fallback：太長時改用的取法。"""
    prefix = unspace(prefix)
    p = re.sub(r"[" + COLON + r"]\s*$", "", prefix.rstrip(" \t　"))
    chunks = [c for c in re.split(r"\t+|[ ]{2,}|　+|[_＿]{2,}|[。；;]", p) if c.strip()]
    if not chunks:
        return None
    lab = clean_label(chunks[-1])
    if re.search(r"[" + COLON + "]", lab):
        parts = re.split(r"[" + COLON + "]", lab)
        lab = clean_label(parts[-1]) or clean_label(parts[0])
    if lab and label_length(lab) <= QUESTION_LABEL_MAX:
        return lab
    return fallback(prefix)


@dataclass
class Option:
    name: str
    span: tuple[int, int]
    fill: tuple[int, int] | None            # 附帶的填寫區（unit 文字中的位置）
    inner: list[tuple[str, tuple[int, int]]]   # 選項後面的填寫欄位（標籤, 位置）
    mark: int
    end: int
    sub_label: str | None = None
    sub: list["Option"] = field(default_factory=list)


def _option(seg: str, start: int, has_sub: bool) -> tuple[str, tuple[int, int], tuple[int, int] | None, list]:
    i = len(seg) - len(seg.lstrip(" \t　\xa0"))
    fill = None
    m = BLANK_PAREN_RE.match(seg, i)
    if m:                                                    # 「□(　)提案單」：括號是名稱前的填寫區
        fill = (start + m.end() - len(m.group(0).lstrip(" \t　")), start + m.end())
        i = m.end()
        i += len(seg[i:]) - len(seg[i:].lstrip(" \t　"))
    cm = CUT_RE.search(seg, i)
    end = cm.start() if cm else len(seg)
    name, rest = seg[i:end], seg[end:]
    pm = re.search(r"[，,；;]", name)
    if pm and re.match(r"^[\s　]*(?:[" + COLON + r"]|[_＿]{2,})", rest):   # 「否，同批號，共____件」→「否」
        end = i + pm.start()
        name, rest = seg[i:end], seg[end:]
    name = name.strip(" \t　：:︰。．.，,、；;")
    if fill is None:
        fm = re.match(r"^[\s　]*[" + COLON + r"]?[\s　]*(?:[_＿]{2,}|[（(][\s　_＿]*[）)])", rest)
        if fm and not re.match(r"[\s　_＿]*[年月日/]", rest[fm.end():]):   # 「____年____月」是日期
            s = start + end + fm.end() - len(fm.group(0).lstrip(" \t　：:︰"))
            fill = (s, start + end + fm.end())
    inner = []
    for m in INNER_RE.finditer(seg, i + len(name)):
        lab = clean_label(m.group("label"))
        if not lab or (fill and start + m.start("label") < fill[1]):
            continue
        if lab in DATE_WORDS or lab in AMOUNT_WORDS or re.match(r"[\s　_＿]*[年月日時分]", seg[m.end():]):
            continue                                       # 日期的一部分，交給日期規則
        if has_sub and m.end() >= len(seg.rstrip(" \t　")):
            continue                                       # 子題的題目（「職稱︰○醫師…」），不是填寫欄位
        g = "blank" if m.group("blank") is not None else "blank2"
        inner.append((lab, (start + m.start(g), start + m.end(g))))
    return name, (start + i, start + i + len(name)), fill, inner


def _same_char_subs(text: str, pos: list[int], end: int, line_head: Callable[[int], bool]) -> list[int]:
    """同樣字元的子選項：選項以冒號結尾、同一行後面還有框（「□Inspection and registration：□Medicine…」），
    那些框是它的子選項，從主選項的框中拿掉。回傳主選項的框。"""
    main: list[int] = []
    k = 0
    while k < len(pos):
        main.append(pos[k])
        nxt = pos[k + 1] if k + 1 < len(pos) else end
        j = k + 1
        if j < len(pos) and re.search(r"[" + COLON + r"][\s　]*$", text[pos[k] + 1:nxt]) and not line_head(pos[j]):
            while j < len(pos) and not line_head(pos[j]):
                j += 1
        k = j
    return main


def parse_group(text: str, start: int, end: int, ch: str,
                line_head: Callable[[int], bool] = lambda i: False) -> list[Option]:
    """text[start:end] 內以字元 ch 的框切開的選項；選項內有其他字元的框（或同一行、冒號後面的同字元框）時，
    那些框是它的子選項。line_head(i)：位置 i 的框是否在行首。"""
    pos = [i for i in range(start, end) if text[i] == ch]
    main = _same_char_subs(text, pos, end, line_head)
    opts = []
    for k, p in enumerate(main):
        e = main[k + 1] if k + 1 < len(main) else end
        seg = text[p + 1:e]
        same = [q for q in pos if p < q < e]
        sub_i = next((j for j, c in enumerate(seg) if c in MARK_SET and (c != ch or p + 1 + j in same)), None)
        head = seg if sub_i is None else seg[:sub_i]
        name, span, fill, inner = _option(head, p + 1, sub_i is not None)
        o = Option(name, span, fill, inner, p, e)
        if sub_i is not None:
            sm = re.search(r"([^\s　：:︰，,；;_＿]+)[" + COLON + r"][\s　]*$", head)
            # 冒號緊接在選項名稱後面（「□Inspection and registration：□…」）：子題名稱就是選項名稱
            if sm and p + 1 + sm.start(1) >= span[1] and not re.search(r"[_＿【】→]", sm.group(1))                     and label_length(clean_label(sm.group(1))) <= SUB_LABEL_MAX:
                o.sub_label = clean_label(sm.group(1))     # 「由醫療人員轉知︰職稱︰○…」→ 子題「職稱」
            o.sub = parse_group(text, p + 1 + sub_i, e, seg[sub_i], line_head)
        opts.append(o)
    return opts


# ================================================================ 轉成 FieldCandidate

@dataclass
class OptionRange:
    """一個選項在原文中的範圍：落在裡面的其他欄位（底線、日期）掛到這一題底下。"""
    locations: list[Location]
    parents: list[Parent]
    name: str
    node: str | None


@dataclass
class ChoiceResult:
    candidates: list[FieldCandidate]
    ranges: list[OptionRange]
    used_left: bool


Locate = Callable[[int, tuple[int, int]], Location | None]


def detect_choices(paras: list[str], locate: Locate, make: Callable, *, has_question: bool,
                   left_label: str | None, prev_label: Callable[[int], str | None],
                   label_fallback: Callable[[str], str | None], default_label: dict[str, str],
                   checkbox_label_max_len: int = 30) -> ChoiceResult:
    """paras：已正規化勾選符號的段落文字。locate(段, 區段) → 位置。make(rule, label, type, options, multiple,
    loc, direction) → FieldCandidate。prev_label(段)：題目找不到時，上一段的標籤。"""
    out: list[FieldCandidate] = []
    ranges: list[OptionRange] = []
    used_left = False

    def loc_of(u: Unit, a: int, b: int) -> Location | None:
        """位置：範圍內第一個字所在的段落，取該段落內的部分。"""
        b = max(a + 1, b)
        first = next((u.orig[i][0] for i in range(a, min(b, len(u.orig))) if u.orig[i] is not None), None)
        return None if first is None else locate(first, u.ranges(a, b)[first])

    for u in build_units(paras):
        t = u.text
        marks = [i for i, c in enumerate(t) if c in MARK_SET]
        if not marks:
            continue
        prefix = t[:marks[0]]
        multiple = bool(MULTI_RE.search(t))
        opts = parse_group(t, marks[0], len(t), t[marks[0]], u.at_line_head)
        standalone = (is_blank(prefix) and not has_question and len(opts) >= 2
                      and all(u.at_line_head(o.mark) for o in opts))
        groups = [[o] for o in opts] if standalone else [opts]

        def emit_group(g: list[Option], label: str, parents: list[Parent], direction: str) -> None:
            first_pi = u.orig[g[0].mark][0] if u.orig[g[0].mark] else None
            end_i = max((o.span[1] for o in g if u.orig[o.mark] and u.orig[o.mark][0] == first_pi),
                        default=g[0].mark + 1)
            loc = loc_of(u, g[0].mark, end_i)
            if loc is None:
                return
            q = make("I2", label, "choice", [o.name for o in g if o.name], multiple, loc, direction)
            if len(g) >= 3 and not multiple and len({u.orig[o.mark][0] for o in g if u.orig[o.mark]}) >= 3:
                q.add_note(NOTE_MULTILINE)
            q.parents = list(parents)
            out.append(q)
            here = [*parents, Parent(label=label, node=q.location.node)]
            for o in g:
                stop = o.sub[0].mark if o.sub else o.end
                onode = loc_of(u, o.mark, o.mark + 1)
                locs = [x for x in (locate(pi, r) for pi, r in u.ranges(o.mark, stop).items()) if x is not None]
                ranges.append(OptionRange(locs, list(here), o.name, onode.node if onode else None))
            for o in g:
                many = len(o.inner) + (o.fill is not None) >= 2
                for lab, (a, b) in o.inner:
                    iloc = loc_of(u, a, b) if b > a else loc_of(u, a - 1, a)
                    if iloc is None:
                        continue
                    if b == a and iloc.span:                  # 行尾的「標籤：」：填寫位置在冒號之後
                        iloc.span = (iloc.span[1], iloc.span[1])
                    c = make("I5", lab, "text", [], False, iloc, "inline")
                    c.parents = here + ([Parent(label=o.name, node=q.location.node)] if many and o.name else [])
                    out.append(c)
                if o.fill is not None and o.name:
                    floc = loc_of(u, *o.fill)
                    if floc is not None:
                        name = "其他" if o.name.startswith("其他") else o.name
                        c = make("I5", name, "text", [], False, floc, "inline")
                        c.parents = list(here)
                        out.append(c)
                if o.sub:
                    emit_group(o.sub, o.sub_label or o.name or default_label["I2"], here, "inline")

        for g in groups:
            first = g[0]
            if len(g) == 1 and not first.sub:
                if t[first.mark] not in BOX_MARKS:        # 單獨一個「○」不是勾選框
                    continue
                k = opts.index(first)
                seg = t[first.mark + 1:opts[k + 1].mark if k + 1 < len(opts) else len(t)]
                body = clean_label(re.split(r"[_＿]{2,}", seg)[0])
                if label_length(body) > checkbox_label_max_len:
                    body = body[:checkbox_label_max_len]
                label = body or question_label(prefix, label_fallback)
                loc = loc_of(u, first.mark, first.mark + 1 + len(seg.rstrip()))
                if loc is not None:
                    out.append(make("I3", label or default_label["I3"], "checkbox", [], False, loc, "inline"))
                continue
            label = question_label(prefix, label_fallback) if not standalone else None
            direction = "inline"
            if not label and left_label:
                label, direction, used_left = left_label, "right", True
            if not label and u.orig[marks[0]] is not None:
                label = prev_label(u.orig[marks[0]][0])
            emit_group(g, label or default_label["I2"], [], direction)
    return ChoiceResult(out, ranges, used_left)


def attach_to_options(cands: list[FieldCandidate], result: ChoiceResult) -> list[FieldCandidate]:
    """其他規則的欄位：
    - 底線欄位（I1）和選項附帶的填寫區重疊：留填寫區（同一個位置）
    - 落在某個選項範圍內的底線、日期、提示句：掛到這一題底下；同一個選項裡有兩個以上時，再多一層選項名稱
    回傳留下的欄位。"""
    fills = [c.location for c in result.candidates if c.detected_by == "I5"]

    def same_place(a: Location, b: Location) -> bool:
        return (a.node == b.node and a.span is not None and b.span is not None
                and a.span[0] < b.span[1] and b.span[0] < a.span[1])

    keep = [c for c in cands if not (c.detected_by == "I1" and any(same_place(c.location, f) for f in fills))]
    inner: dict[int, list[FieldCandidate]] = {}
    for c in keep:
        if c.detected_by not in ("I1", "I4", "I6") or not c.location.span:
            continue
        for k, r in enumerate(result.ranges):
            if any(x.node == c.location.node and x.span and x.span[0] <= c.location.span[0] < x.span[1]
                   for x in r.locations):
                inner.setdefault(k, []).append(c)
                break
    for k, cs in inner.items():
        r = result.ranges[k]
        for c in cs:
            c.parents = list(r.parents) + ([Parent(label=r.name, node=r.node)] if len(cs) >= 2 and r.name else [])
    return keep
