"""Form Schema：欄位樹的資料模型、由偵測結果組樹、驗證（規格第 6 節）。

欄位樹：
- 節點分兩種：群組（type = "group"，只有標籤，位置可有可無，例如上層標題所在的格）與欄位（其他型別）。
- 欄位也可以有子節點：明細表的欄、選擇題「其他」的說明、勾選框群組底下的欄位。
- 標籤就是範本上的原文；層級由樹表示（不再把上層串進標籤）。同名欄位由樹上的位置區分。
- id：全樹不重複的流水號 f01、f02…（依樹的順序），建立後不變，審核規則用它；畫面不顯示。
"""
from __future__ import annotations

from typing import Iterable, Iterator, Literal

from pydantic import BaseModel, field_validator

from .detect import llm_hooks
from .ir import Document, Paragraph
from .models import Anchor, Confidence, FieldCandidate, Location, NodeType

SCHEMA_VERSION = 2
GROUP = "group"
PATH_SEP = "／"        # 路徑文字（顯示用）：上層標籤以「／」連接


class Field(BaseModel):
    id: str                  # 流水號 f01、f02…：後台內部編號，建立後不變，不顯示給使用者
    label: str               # 範本上的原文
    type: NodeType           # 欄位型別；群組為 "group"
    format_hint: str | None = None
    options: list[str] = []
    multiple: bool = False
    required: bool = False
    location: Location | None = None     # 填寫位置；群組可省略（或為標題所在的位置）
    label_node: str | None = None        # 標籤文字所在的位置（文件樹路徑）
    anchor: Anchor | None = None
    detected_by: str = "manual"          # 規則代號，或 "manual"（使用者手動新增）
    children: list["Field"] = []
    note: str | None = None              # 覆核介面「備註」（例如「型別不確定」）
    blank_rows: int | None = None        # 明細表：範本中的空白列數
    confidence: Confidence = "high"      # low：規則不確定是否為欄位
    region: str | None = None            # 所屬區塊代號
    enabled: bool = True                 # 覆核時是否採用；儲存時只留啟用的節點

    @property
    def is_group(self) -> bool:
        return self.type == GROUP


Field.model_rebuild()


class FormSchema(BaseModel):
    schema_version: int = SCHEMA_VERSION
    name: str
    source_format: Literal["docx", "xlsx", "pdf"]
    source_filename: str
    fields: list[Field]              # 樹的第一層

    @field_validator("schema_version")
    @classmethod
    def _version(cls, v: int) -> int:
        if v != SCHEMA_VERSION:
            raise ValueError(f"不支援的欄位定義版本 {v}（目前為 {SCHEMA_VERSION}），請重新上傳範本")
        return v

    # ---- 走訪 ----
    def walk(self) -> Iterator[tuple[Field, list[Field]]]:
        """依樹的順序（先序）走訪：(節點, 上層節點清單（由外到內）)。"""
        yield from walk(self.fields)

    def all_nodes(self) -> list[Field]:
        return [f for f, _ in self.walk()]

    def all_fields(self) -> list[Field]:
        """所有欄位節點（不含群組），依樹的順序。"""
        return [f for f, _ in self.walk() if not f.is_group]

    def find(self, fid: str) -> Field | None:
        return next((f for f, _ in self.walk() if f.id == fid), None)

    def parent_of(self, fid: str) -> Field | None:
        for f, anc in self.walk():
            if f.id == fid:
                return anc[-1] if anc else None
        return None

    def value_fields(self) -> list[tuple[Field, str]]:
        """要取值、審核的欄位與它的路徑文字：群組不算；明細表底下的欄位屬於明細表（見 detail_columns）。"""
        out = []

        def visit(nodes: list[Field], anc: list[Field]) -> None:
            for f in nodes:
                if not f.is_group:
                    out.append((f, path_text(anc, f)))
                if f.type != "detail_table":
                    visit(f.children, [*anc, f])

        visit(self.fields, [])
        return out

    def path_text(self, fid: str) -> str:
        """路徑文字，例如「收件者／公司名稱」。"""
        for f, anc in self.walk():
            if f.id == fid:
                return path_text(anc, f)
        return fid


def walk(nodes: list[Field], ancestors: list[Field] | None = None) -> Iterator[tuple[Field, list[Field]]]:
    ancestors = ancestors or []
    for n in nodes:
        yield n, ancestors
        yield from walk(n.children, [*ancestors, n])


def path_text(ancestors: list[Field], f: Field) -> str:
    return PATH_SEP.join([*(a.label for a in ancestors), f.label])


def detail_columns(table: Field) -> list[tuple[Field, str]]:
    """明細表的欄：（欄位, 在明細表內的路徑文字，例如「Type of Purchase／Equipment」）。"""
    return [(f, path_text(anc, f)) for f, anc in walk(table.children) if not f.is_group]


# ---------------------------------------------------------------- 流水號

def serial_id(n: int) -> str:
    return f"f{n:02d}"


def next_id(nodes: list[Field]) -> str:
    """樹上目前最大的流水號 + 1。"""
    n = 0
    for f, _ in walk(nodes):
        if f.id.startswith("f") and f.id[1:].isdigit():
            n = max(n, int(f.id[1:]))
    return serial_id(n + 1)


def renumber(nodes: list[Field]) -> None:
    """依樹的順序重新編流水號（只在剛組好樹、尚未儲存時使用）。"""
    for i, (f, _) in enumerate(walk(nodes), start=1):
        f.id = serial_id(i)


# ---------------------------------------------------------------- 由偵測結果組樹

def _field_from(c: FieldCandidate) -> Field:
    f = Field(id="", label=c.label, type=c.type, format_hint=c.format_hint, options=list(c.options),
              multiple=c.multiple, location=c.location, label_node=c.label_node, anchor=c.anchor,
              detected_by=c.detected_by, note=c.note, blank_rows=c.blank_rows, confidence=c.confidence,
              region=c.region, enabled=c.confidence == "high")
    f.children = build_tree(c.children)
    return f


def _matches(n: Field, label: str, node: str | None) -> bool:
    if n.label != label:
        return False
    if node is None:
        return True
    return node in (n.label_node, n.location.node if n.location else None)


def build_tree(cands: list[FieldCandidate]) -> list[Field]:
    """偵測結果（依文件順序、各有上層清單）→ 欄位樹。上層標籤與位置相同的合併成同一個群組；
    上層正好是另一個欄位（例如選擇題、勾選框群組）時，掛在那個欄位底下。"""
    roots: list[Field] = []
    for c in cands:
        container = roots
        for p in c.parents:
            n = next((x for x in container if _matches(x, p.label, p.node)), None)
            if n is None:
                n = Field(id="", label=p.label, type=GROUP, label_node=p.node,
                          location=Location(node=p.node) if p.node else None, detected_by=c.detected_by)
                container.append(n)
            container = n.children
        f = _field_from(c)
        # 先前已經有同標籤、同位置的群組（子欄位先出現）→ 這個欄位取代群組，接收它的子節點
        g = next((x for x in container if x.is_group and _matches(x, f.label, f.label_node)), None)
        if g is not None:
            f.children = g.children + f.children
            container[container.index(g)] = f
        else:
            container.append(f)
    _group_state(roots)
    return roots


def _group_state(nodes: list[Field]) -> None:
    """群組的啟用與信心依子節點：有任一子節點啟用就啟用。"""
    for n in nodes:
        _group_state(n.children)
        if n.is_group:
            n.enabled = any(ch.enabled for ch in n.children) if n.children else n.enabled
            n.confidence = "high" if n.enabled else "low"


def build_schema(name: str, doc: Document, candidates: list[FieldCandidate],
                 source_filename: str = "") -> FormSchema:
    fields = build_tree(candidates)
    renumber(fields)
    required = llm_hooks.suggest_required(name, fields)                     # 【LLM-H4】
    for f, _ in walk(fields):
        f.required = f.id in required
    return FormSchema(name=name.strip(), source_format=doc.source_format,
                      source_filename=source_filename, fields=fields)


def enabled_only(nodes: list[Field]) -> list[Field]:
    """只留啟用的節點（停用節點連同子節點一起去掉）；沒有子節點的群組也去掉。"""
    out = []
    for n in nodes:
        if not n.enabled:
            continue
        m = n.model_copy(update={"children": enabled_only(n.children)})
        if m.is_group and not m.children:
            continue
        out.append(m)
    return out


# ---------------------------------------------------------------- 驗證

def _check_location(f: Field, doc: Document, where: str) -> str | None:
    loc = f.location
    if loc is None:
        return None if f.is_group else f"{where}沒有指定位置"
    if doc.source_format == "pdf" and loc.bbox is not None:
        if loc.page is None or not (0 <= loc.page < len(doc.page_sizes)):
            return f"{where}的頁碼不存在"
        w, h = doc.page_sizes[loc.page]
        x0, top, x1, bottom = loc.bbox
        if not (0 <= x0 < x1 <= w + 0.5 and 0 <= top < bottom <= h + 0.5):
            return f"{where}的框選範圍超出頁面（頁面大小 {w:.0f} × {h:.0f} pt）或寬高為 0"
        if loc.node is None:
            return None
    if loc.node is None:
        return None if f.is_group else f"{where}沒有指定位置"
    w = doc.where(loc.node)
    if w is None:
        return f"{where}的位置不存在（{loc.node}）"
    if loc.span is not None:
        node = w.node
        if isinstance(node, Paragraph):
            text = node.text
        elif w.cell is not None and node is w.cell:
            text = w.cell.text
        else:
            return f"{where}的字元區段只能用在段落或儲存格"
        s, e = loc.span
        if not (0 <= s <= e <= len(text)):
            return f"{where}的字元區段超出文字範圍"
    return None


def validate_schema(schema: FormSchema, doc: Document | None = None,
                    existing_names: Iterable[str] = ()) -> list[str]:
    """回傳錯誤訊息，空清單表示通過。
    existing_names：其他表單種類的名稱（不含本身），用於檢查表單名稱重複。
    doc：範本的 Document IR，用於檢查位置是否存在；None 時略過位置檢查。"""
    errors: list[str] = []
    name = schema.name.strip()
    if not name:
        errors.append("表單名稱不可空白")
    elif name in {n.strip() for n in existing_names}:
        errors.append(f"表單名稱「{name}」已存在")

    ids: set[str] = set()
    for f, anc in schema.walk():
        where = f"「{path_text(anc, f) if f.label.strip() else f.id}」"
        if not f.label.strip():
            errors.append(f"{where}的標籤不可空白")
        if f.id in ids:
            errors.append(f"編號 {f.id} 重複")
        ids.add(f.id)
        if f.type == "choice" and len([o for o in f.options if o.strip()]) < 2:
            errors.append(f"{where}為選項型別，至少要有 2 個選項")
        if f.type == "detail_table" and not f.children:
            errors.append(f"明細表{where}至少要有 1 個子欄位")
        if f.is_group and not f.children:
            errors.append(f"群組{where}底下沒有欄位")
        if doc is not None:
            err = _check_location(f, doc, where)
            if err:
                errors.append(err)
    return errors
