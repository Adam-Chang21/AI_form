"""Streamlit 頁面共用：草稿（覆核中的表單種類）與欄位表格的轉換。"""
from __future__ import annotations

import re
import sys
import uuid
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:          # 未以 pip install -e 安裝時也能執行
    sys.path.insert(0, str(_ROOT))

import pandas as pd  # noqa: E402

from aieip.core.detect import detect_fields  # noqa: E402
from aieip.core.ir import Document  # noqa: E402
from aieip.core.models import RULE_NAMES, Location  # noqa: E402
from aieip.core.parsers import parse_bytes  # noqa: E402
from aieip.core.schema import Field, FormSchema, build_schema, child_id, serial_id  # noqa: E402
from aieip.core.store import FormTypeRecord  # noqa: E402

from aieip.app.preview import format_location  # noqa: E402

TYPE_LABELS = {"text": "文字", "number": "數字", "date": "日期", "choice": "選項", "checkbox": "核取",
               "signature": "簽章", "detail_table": "明細表"}
TYPE_FROM_LABEL = {v: k for k, v in TYPE_LABELS.items()}
FORMAT_LABELS = {None: "無", "phone": "電話", "email": "Email", "tw_id": "身分證"}
FORMAT_FROM_LABEL = {v: k for k, v in FORMAT_LABELS.items()}

PAGE_LIST = "views/1_表單種類清單.py"
PAGE_UPLOAD = "views/2_上傳與命名.py"
PAGE_REVIEW = "views/3_欄位覆核.py"

UNCERTAIN_NOTE = "型別不確定"


def new_draft(*, name: str, filename: str, source: bytes, doc: Document, fields: list[Field],
              form_id: int | None = None) -> dict:
    return {
        "token": uuid.uuid4().hex[:8],     # 區分不同草稿的元件 key
        "form_id": form_id,
        "name": name,
        "filename": filename,
        "source": source,
        "doc": doc,
        "fields": fields,
        "enabled": {f.id: True for f in fields},
        "editor_ver": 0,
    }


def draft_from_upload(name: str, filename: str, data: bytes) -> dict:
    doc = parse_bytes(data, filename)
    candidates = detect_fields(doc)
    schema = build_schema(name, doc, candidates, source_filename=filename)
    return new_draft(name=name, filename=filename, source=data, doc=doc, fields=schema.fields)


def draft_from_record(rec: FormTypeRecord) -> dict:
    doc = parse_bytes(rec.template_bytes, rec.source_filename)
    fields = [f.model_copy(deep=True) for f in rec.schema.fields]
    return new_draft(name=rec.name, filename=rec.source_filename, source=rec.template_bytes, doc=doc,
                     fields=fields, form_id=rec.id)


def uncertain_ids(fields: list[Field]) -> set[str]:
    out = set()
    for f in fields:
        for x in [f, *f.children]:
            if x.note and UNCERTAIN_NOTE in x.note:
                out.add(x.id)
    return out


# ---------------------------------------------------------------- 欄位表格

COLUMNS = ["編號", "啟用", "標籤", "型別", "格式", "選項", "多選", "必填", "位置", "偵測依據", "備註"]


def split_options(text: str) -> list[str]:
    return [o.strip() for o in re.split(r"[、,，;；\n]", text or "") if o.strip()]


def fields_to_df(draft: dict) -> pd.DataFrame:
    doc: Document = draft["doc"]
    rows = []
    for f in draft["fields"]:
        note = f.note or ""
        if f.type == "detail_table":
            extra = f"子欄位 {len(f.children)} 個" + (f"、空白 {f.blank_rows} 列" if f.blank_rows else "")
            note = f"{note}；{extra}" if note else extra
        rows.append({
            "編號": f.id,
            "啟用": draft["enabled"].get(f.id, True),
            "標籤": f.label,
            "型別": TYPE_LABELS[f.type],
            "格式": FORMAT_LABELS.get(f.format_hint, "無"),
            "選項": "、".join(f.options),
            "多選": f.multiple,
            "必填": f.required,
            "位置": format_location(doc, f.location),
            "偵測依據": RULE_NAMES.get(f.detected_by, f.detected_by),
            "備註": ("🟠 " if UNCERTAIN_NOTE in note else "") + note,
        })
    return pd.DataFrame(rows, columns=COLUMNS)


def apply_df(draft: dict, df: pd.DataFrame) -> None:
    """把編輯後的表格寫回草稿中的欄位。"""
    by_id = {f.id: f for f in draft["fields"]}
    for _, row in df.iterrows():
        f = by_id.get(row["編號"])
        if f is None:
            continue
        draft["enabled"][f.id] = bool(row["啟用"])
        f.label = str(row["標籤"] or "").strip()
        f.type = TYPE_FROM_LABEL.get(row["型別"], f.type)
        f.format_hint = FORMAT_FROM_LABEL.get(row["格式"])
        f.options = split_options(str(row["選項"] or "")) if f.type == "choice" else []
        f.multiple = bool(row["多選"]) if f.type == "choice" else False
        f.required = bool(row["必填"])


CHILD_COLUMNS = ["編號", "標籤", "型別", "格式", "必填"]


def children_to_df(parent: Field) -> pd.DataFrame:
    rows = [{"編號": c.id, "標籤": c.label, "型別": TYPE_LABELS[c.type],
             "格式": FORMAT_LABELS.get(c.format_hint, "無"), "必填": c.required} for c in parent.children]
    return pd.DataFrame(rows, columns=CHILD_COLUMNS)


def apply_children_df(parent: Field, df: pd.DataFrame) -> None:
    old = {c.id: c for c in parent.children}
    used = set(old)
    new_children: list[Field] = []
    for _, row in df.iterrows():
        label = str(row.get("標籤") or "").strip()
        cid = row.get("編號")
        ctype = TYPE_FROM_LABEL.get(row.get("型別"), "text")
        if ctype == "detail_table":
            ctype = "text"
        fmt = FORMAT_FROM_LABEL.get(row.get("格式"))
        required = bool(row.get("必填")) if pd.notna(row.get("必填")) else False
        if isinstance(cid, str) and cid in old:
            c = old[cid]
            c.label, c.type, c.format_hint, c.required = label, ctype, fmt, required
            new_children.append(c)
            continue
        if not label:
            continue                      # 新增但尚未填標籤的空白列
        n = 1
        while child_id(parent.id, n) in used:
            n += 1
        nid = child_id(parent.id, n)
        used.add(nid)
        new_children.append(Field(id=nid, label=label, type=ctype, format_hint=fmt, required=required,
                                  location=parent.location.model_copy(), detected_by="manual"))
    parent.children = new_children


def next_field_id(fields: list[Field]) -> str:
    used = {f.id for f in fields}
    n = len(fields) + 1
    while serial_id(n) in used:
        n += 1
    # 避免與既有的較大流水號交錯：取目前最大流水號 + 1
    nums = [int(m.group(1)) for f in fields if (m := re.fullmatch(r"f(\d+)", f.id))]
    if nums:
        n = max(n, max(nums) + 1)
        while serial_id(n) in used:
            n += 1
    return serial_id(n)


def schema_from_draft(draft: dict, name: str | None = None) -> FormSchema:
    doc: Document = draft["doc"]
    fields = [f for f in draft["fields"] if draft["enabled"].get(f.id, True)]
    return FormSchema(name=(name if name is not None else draft["name"]).strip(), source_format=doc.source_format,
                      source_filename=draft["filename"], fields=[f.model_copy(deep=True) for f in fields])


def manual_field(fid: str, label: str, ftype: str, loc: Location, anchor) -> Field:
    return Field(id=fid, label=label.strip(), type=ftype, location=loc, anchor=anchor, detected_by="manual")
