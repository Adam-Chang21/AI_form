"""Form Schema 資料模型與驗證（規格第 6 節）。"""
from __future__ import annotations

from typing import Iterable, Literal

from pydantic import BaseModel

from .detect import llm_hooks
from .ir import Document, Paragraph, Table
from .models import Anchor, FieldCandidate, FieldType, Location

SCHEMA_VERSION = 1


class Field(BaseModel):
    id: str                  # 本版為 f01、f02…（【LLM-H1】之後改為英文代號）
    label: str
    type: FieldType
    format_hint: str | None = None
    options: list[str] = []
    multiple: bool = False
    required: bool = False
    location: Location
    anchor: Anchor | None = None
    detected_by: str         # 規則代號，或 "manual"（使用者手動新增）
    children: list["Field"] = []
    note: str | None = None          # 覆核介面「備註」欄（例如「型別不確定」「含巢狀表格」）
    blank_rows: int | None = None    # 明細表：範本中的空白列數


Field.model_rebuild()


class FormSchema(BaseModel):
    schema_version: int = SCHEMA_VERSION
    name: str
    source_format: Literal["docx", "xlsx", "pdf"]
    source_filename: str
    fields: list[Field]

    def all_fields(self) -> list[Field]:
        out = []
        for f in self.fields:
            out.append(f)
            out.extend(f.children)
        return out


def serial_id(n: int) -> str:
    return f"f{n:02d}"


def child_id(parent_id: str, n: int) -> str:
    return f"{parent_id}_{n:02d}"


def candidate_to_field(c: FieldCandidate, fid: str) -> Field:
    children = [
        Field(id=child_id(fid, i), label=ch.label, type=ch.type, format_hint=ch.format_hint,
              options=list(ch.options), multiple=ch.multiple, location=ch.location, anchor=ch.anchor,
              detected_by=ch.detected_by, note=ch.note)
        for i, ch in enumerate(c.children, start=1)
    ]
    return Field(id=fid, label=c.label, type=c.type, format_hint=c.format_hint, options=list(c.options),
                 multiple=c.multiple, location=c.location, anchor=c.anchor, detected_by=c.detected_by,
                 children=children, note=c.note, blank_rows=c.blank_rows)


def build_schema(name: str, doc: Document, candidates: list[FieldCandidate],
                 source_filename: str = "") -> FormSchema:
    ids = llm_hooks.suggest_field_ids([c.label for c in candidates])      # 【LLM-H1】
    if not ids or len(ids) != len(candidates) or len(set(ids)) != len(ids):
        ids = [serial_id(i) for i in range(1, len(candidates) + 1)]
    fields = [candidate_to_field(c, fid) for c, fid in zip(candidates, ids)]
    required = llm_hooks.suggest_required(name, fields)                     # 【LLM-H4】
    for f in fields:
        f.required = f.id in required
    return FormSchema(name=name.strip(), source_format=doc.source_format,
                      source_filename=source_filename, fields=fields)


# ---------------------------------------------------------------- 驗證

def _check_location(f: Field, doc: Document) -> str | None:
    loc = f.location
    where = f"欄位「{f.label or f.id}」"
    if doc.source_format == "pdf" and loc.bbox is not None:
        if loc.page is None or not (0 <= loc.page < len(doc.page_sizes)):
            return f"{where}的頁碼不存在"
        w, h = doc.page_sizes[loc.page]
        x0, top, x1, bottom = loc.bbox
        if not (0 <= x0 < x1 <= w + 0.5 and 0 <= top < bottom <= h + 0.5):
            return f"{where}的框選範圍超出頁面（頁面大小 {w:.0f} × {h:.0f} pt）或寬高為 0"
        if loc.block is None:
            return None
    if loc.block is None:
        return f"{where}沒有指定位置"
    if not (0 <= loc.block < len(doc.blocks)):
        return f"{where}的位置不存在（區塊 {loc.block}）"
    block = doc.blocks[loc.block]
    if isinstance(block, Table):
        if loc.row is None or loc.col is None:
            return f"{where}的位置缺少列或欄"
        cell = block.cell_at(loc.row, loc.col)
        if cell is None:
            return f"{where}的儲存格（第 {loc.row + 1} 列、第 {loc.col + 1} 欄）不存在"
        if loc.paragraph is not None:
            if not (0 <= loc.paragraph < len(cell.paragraphs)):
                return f"{where}的儲存格段落不存在"
            text = cell.paragraphs[loc.paragraph]
        else:
            text = cell.text
    else:
        assert isinstance(block, Paragraph)
        if loc.row is not None or loc.col is not None:
            return f"{where}的位置指向段落，但填了列或欄"
        text = block.text
    if loc.span is not None:
        s, e = loc.span
        if not (0 <= s <= e <= len(text)):
            return f"{where}的字元區段超出文字範圍"
    return None


def validate_schema(schema: FormSchema, doc: Document | None = None,
                    existing_names: Iterable[str] = ()) -> list[str]:
    """回傳錯誤訊息，空清單表示通過。
    existing_names：其他表單種類的名稱（不含本身），用於檢查名稱重複。
    doc：範本的 Document IR，用於檢查位置是否存在；None 時略過位置檢查。"""
    errors: list[str] = []
    name = schema.name.strip()
    if not name:
        errors.append("表單名稱不可空白")
    elif name in {n.strip() for n in existing_names}:
        errors.append(f"表單名稱「{name}」已存在")

    ids: set[str] = set()
    for f in schema.all_fields():
        if not f.label.strip():
            errors.append(f"欄位 {f.id} 的標籤不可空白")
        if f.id in ids:
            errors.append(f"欄位代號 {f.id} 重複")
        ids.add(f.id)
        if f.type == "choice" and len([o for o in f.options if o.strip()]) < 2:
            errors.append(f"欄位「{f.label or f.id}」為選項型別，至少要有 2 個選項")
        if f.type == "detail_table" and not f.children:
            errors.append(f"明細表「{f.label or f.id}」至少要有 1 個子欄位")
        if doc is not None:
            err = _check_location(f, doc)
            if err:
                errors.append(err)
    return errors
