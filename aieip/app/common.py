"""Streamlit 頁面共用：草稿（覆核中的表單種類）與欄位樹的編輯操作。"""
from __future__ import annotations

import re
import sys
import uuid
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:          # 未以 pip install -e 安裝時也能執行
    sys.path.insert(0, str(_ROOT))

from aieip.core.detect import detect_fields  # noqa: E402
from aieip.core.ir import Document  # noqa: E402
from aieip.core.models import Location  # noqa: E402
from aieip.core.parsers import parse_bytes  # noqa: E402
from aieip.core.schema import GROUP, Field, FormSchema, build_schema, enabled_only, next_id, path_text, walk  # noqa: E402
from aieip.core.store import FormTypeRecord  # noqa: E402

TYPE_LABELS = {"text": "文字", "number": "數字", "date": "日期", "choice": "選項", "checkbox": "核取",
               "detail_table": "明細表", GROUP: "群組"}
TYPE_FROM_LABEL = {v: k for k, v in TYPE_LABELS.items()}
FORMAT_LABELS = {None: "無", "phone": "電話", "email": "Email", "tw_id": "身分證"}
FORMAT_FROM_LABEL = {v: k for k, v in FORMAT_LABELS.items()}

PAGE_LIST = "views/1_表單種類清單.py"
PAGE_UPLOAD = "views/2_上傳與命名.py"
PAGE_REVIEW = "views/3_欄位覆核.py"
PAGE_RULES = "views/4_審核規則.py"
PAGE_AUDIT = "views/5_文件審核.py"

UNCERTAIN_NOTE = "型別不確定"
TOP = "（最上層）"


def new_draft(*, name: str, filename: str, source: bytes, doc: Document, fields: list[Field],
              form_id: int | None = None) -> dict:
    return {
        "token": uuid.uuid4().hex[:8],     # 區分不同草稿的元件 key
        "form_id": form_id,
        "name": name,
        "filename": filename,
        "source": source,
        "doc": doc,
        "fields": fields,                  # 欄位樹（第一層）；啟用狀態記在各節點的 enabled
        "selected": fields[0].id if fields else None,
        "collapsed": set(),                # 收合的節點 id
        "ver": 0,                          # 樹的結構改變（新增、刪除、搬移）時加 1，編輯區的元件重建
    }


def draft_from_upload(name: str, filename: str, data: bytes, progress=None) -> dict:
    """新上傳：低信心的欄位預設不啟用（build_schema 依信心設定）。
    progress(說明, 已完成數, 總數)：進度回報（介面顯示用）；總數為 0 表示還不知道有幾題。"""
    report = progress or (lambda *_: None)
    report("解析範本", 0, 0)
    doc = parse_bytes(data, filename)
    report("規則偵測欄位", 0, 0)
    candidates = detect_fields(doc, source=data, progress=progress)
    schema = build_schema(name, doc, candidates, source_filename=filename)
    return new_draft(name=name, filename=filename, source=data, doc=doc, fields=schema.fields)


def draft_from_record(rec: FormTypeRecord) -> dict:
    """從資料庫開啟：存的都是確認過的節點，一律啟用。"""
    doc = parse_bytes(rec.template_bytes, rec.source_filename)
    fields = [f.model_copy(deep=True) for f in rec.schema.fields]
    for f, _ in walk(fields):
        f.enabled = True
    return new_draft(name=rec.name, filename=rec.source_filename, source=rec.template_bytes, doc=doc,
                     fields=fields, form_id=rec.id)


def uncertain_ids(fields: list[Field]) -> set[str]:
    return {f.id for f, _ in walk(fields) if f.note and UNCERTAIN_NOTE in f.note}


def split_options(text: str) -> list[str]:
    return [o.strip() for o in re.split(r"[、,，;；\n]", text or "") if o.strip()]


# ---------------------------------------------------------------- 欄位樹的操作

def find(fields: list[Field], fid: str | None) -> tuple[Field, list[Field]] | None:
    """(節點, 上層節點清單)。"""
    return next(((f, anc) for f, anc in walk(fields) if f.id == fid), None)


def siblings(fields: list[Field], fid: str) -> list[Field] | None:
    """節點所在的那一層清單（第一層或上層的 children）。"""
    hit = find(fields, fid)
    if hit is None:
        return None
    _, anc = hit
    return anc[-1].children if anc else fields


def descendants(f: Field) -> set[str]:
    return {x.id for x, _ in walk(f.children)}


def parent_choices(fields: list[Field], fid: str) -> dict[str, str]:
    """可以搬到的上層：id → 路徑文字（不含自己與自己的子孫）。TOP 表示最上層。"""
    hit = find(fields, fid)
    banned = {fid} | (descendants(hit[0]) if hit else set())
    out = {TOP: TOP}
    for f, anc in walk(fields):
        if f.id not in banned:
            out[f.id] = path_text(anc, f)
    return out


def move(fields: list[Field], fid: str, new_parent: str) -> bool:
    """把節點（連同子節點）搬到 new_parent 底下的最後面；TOP 為最上層。回傳是否有搬。"""
    hit = find(fields, fid)
    if hit is None:
        return False
    node, anc = hit
    cur = anc[-1].id if anc else TOP
    if new_parent == cur or new_parent == fid or new_parent in descendants(node):
        return False
    target = fields if new_parent == TOP else (find(fields, new_parent) or (None,))[0]
    if target is None:
        return False
    siblings(fields, fid).remove(node)
    (fields if new_parent == TOP else target.children).append(node)
    return True


def remove(fields: list[Field], fid: str) -> Field | None:
    """刪除節點（連同子節點），回傳它的上層（最上層時為 None）。"""
    hit = find(fields, fid)
    if hit is None:
        return None
    node, anc = hit
    siblings(fields, fid).remove(node)
    return anc[-1] if anc else None


def add_node(fields: list[Field], ref: str | None, as_child: bool, label: str = "新欄位",
             ftype: str = "text") -> Field:
    """在 ref 底下（as_child）或 ref 之後（同一層）新增一個手動欄位。明細表的子欄位沿用明細表的位置。"""
    f = Field(id=next_id(fields), label=label, type=ftype, detected_by="manual")
    hit = find(fields, ref) if ref else None
    if hit is None:
        fields.append(f)
        return f
    node, _ = hit
    if as_child:
        if node.type == "detail_table" and node.location is not None:
            f.location = node.location.model_copy()
        node.children.append(f)
    else:
        sib = siblings(fields, ref)
        sib.insert(sib.index(node) + 1, f)
    return f


def set_location(f: Field, loc: Location, anchor) -> None:
    f.location = loc
    f.anchor = anchor


def schema_from_draft(draft: dict, name: str | None = None) -> FormSchema:
    """只留啟用的節點。"""
    doc: Document = draft["doc"]
    return FormSchema(name=(name if name is not None else draft["name"]).strip(), source_format=doc.source_format,
                      source_filename=draft["filename"],
                      fields=[f.model_copy(deep=True) for f in enabled_only(draft["fields"])])


def count_fields(fields: list[Field]) -> int:
    return sum(1 for f, _ in walk(fields) if not f.is_group)
