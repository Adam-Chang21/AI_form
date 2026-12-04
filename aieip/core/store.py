"""SQLite 存取（規格第 8 節）。

Document IR 不另外儲存，需要時由 template_blob 重新解析，避免解析邏輯更新後資料不一致。
"""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import PROJECT_ROOT, section
from .schema import FormSchema

DDL = """
CREATE TABLE IF NOT EXISTS form_types (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL UNIQUE,
    source_filename TEXT NOT NULL,
    source_format   TEXT NOT NULL,          -- docx / xlsx / pdf
    template_blob   BLOB NOT NULL,          -- 範本原檔，之後處理填好的文件時需要比對
    schema_json     TEXT NOT NULL,          -- FormSchema 的 JSON
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_rulesets (
    form_type_id    INTEGER PRIMARY KEY,    -- form_types.id；一個表單種類一份規則
    ruleset_json    TEXT NOT NULL,          -- 審核規則（aieip.core.audit.RuleSet）的 JSON
    updated_at      TEXT NOT NULL
);
"""


class DuplicateNameError(ValueError):
    pass


@dataclass
class FormTypeSummary:
    id: int
    name: str
    source_filename: str
    source_format: str
    field_count: int
    created_at: str
    updated_at: str


@dataclass
class FormTypeRecord:
    id: int
    name: str
    source_filename: str
    source_format: str
    template_bytes: bytes
    schema: FormSchema
    created_at: str
    updated_at: str


def default_db_path() -> Path:
    """config.toml 的 store.db_path；設了環境變數 AIEIP_DB_PATH 時用它（測試、開發時換一個資料庫）。"""
    p = Path(os.environ.get("AIEIP_DB_PATH") or section("store").get("db_path", "data/aieip.db"))
    return p if p.is_absolute() else PROJECT_ROOT / p


@contextmanager
def connect(db_path: Path | str | None = None):
    path = Path(db_path) if db_path else default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(DDL)
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def save_form_type(name: str, template_bytes: bytes, schema: FormSchema, form_id: int | None = None,
                   db_path: Path | str | None = None) -> int:
    """新增（form_id 為 None）或更新表單種類，回傳 id。名稱重複時丟出 DuplicateNameError。"""
    name = name.strip()
    schema = schema.model_copy(update={"name": name})
    payload = schema.model_dump_json()
    now = _now()
    with connect(db_path) as conn:
        try:
            if form_id is None:
                cur = conn.execute(
                    "INSERT INTO form_types (name, source_filename, source_format, template_blob, schema_json,"
                    " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (name, schema.source_filename, schema.source_format, sqlite3.Binary(template_bytes),
                     payload, now, now))
                return int(cur.lastrowid)
            cur = conn.execute(
                "UPDATE form_types SET name=?, source_filename=?, source_format=?, template_blob=?,"
                " schema_json=?, updated_at=? WHERE id=?",
                (name, schema.source_filename, schema.source_format, sqlite3.Binary(template_bytes),
                 payload, now, form_id))
            if cur.rowcount == 0:
                raise KeyError(f"表單種類 {form_id} 不存在")
            return form_id
        except sqlite3.IntegrityError as e:
            raise DuplicateNameError(f"表單名稱「{name}」已存在") from e


def load_form_type(form_id: int, db_path: Path | str | None = None) -> FormTypeRecord | None:
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM form_types WHERE id=?", (form_id,)).fetchone()
    if row is None:
        return None
    return FormTypeRecord(
        id=row["id"], name=row["name"], source_filename=row["source_filename"],
        source_format=row["source_format"], template_bytes=bytes(row["template_blob"]),
        schema=FormSchema.model_validate_json(row["schema_json"]),
        created_at=row["created_at"], updated_at=row["updated_at"])


def list_form_types(db_path: Path | str | None = None) -> list[FormTypeSummary]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id, name, source_filename, source_format, schema_json, created_at, updated_at"
            " FROM form_types ORDER BY updated_at DESC, id DESC").fetchall()
    out = []
    for r in rows:
        schema = FormSchema.model_validate_json(r["schema_json"])
        out.append(FormTypeSummary(id=r["id"], name=r["name"], source_filename=r["source_filename"],
                                   source_format=r["source_format"], field_count=len(schema.all_fields()),
                                   created_at=r["created_at"], updated_at=r["updated_at"]))
    return out


def delete_form_type(form_id: int, db_path: Path | str | None = None) -> bool:
    with connect(db_path) as conn:
        cur = conn.execute("DELETE FROM form_types WHERE id=?", (form_id,))
        conn.execute("DELETE FROM audit_rulesets WHERE form_type_id=?", (form_id,))
        return cur.rowcount > 0


def existing_names(exclude_id: int | None = None, db_path: Path | str | None = None) -> list[str]:
    with connect(db_path) as conn:
        rows = conn.execute("SELECT id, name FROM form_types").fetchall()
    return [r["name"] for r in rows if r["id"] != exclude_id]


def name_exists(name: str, exclude_id: int | None = None, db_path: Path | str | None = None) -> bool:
    return name.strip() in existing_names(exclude_id, db_path)


# ---------------------------------------------------------------- 審核規則

def load_ruleset(form_id: int, db_path: Path | str | None = None):
    """表單種類的審核規則；還沒建立回傳 None。表單種類改過名稱時，form_type 換成目前的名稱。"""
    from .audit.models import RuleSet
    with connect(db_path) as conn:
        row = conn.execute("SELECT r.ruleset_json, f.name FROM audit_rulesets r JOIN form_types f"
                           " ON f.id = r.form_type_id WHERE r.form_type_id=?", (form_id,)).fetchone()
    if row is None:
        return None
    rs = RuleSet.model_validate_json(row["ruleset_json"])
    if rs.form_type != row["name"]:
        rs = rs.model_copy(update={"form_type": row["name"],
                                   "rules": [r.model_copy(update={"form_type": row["name"]}) for r in rs.rules]})
    return rs


def save_ruleset(form_id: int, ruleset, db_path: Path | str | None = None):
    """儲存審核規則；版本（version）改成儲存時間，審核結果會記錄用哪一版規則審的。回傳存進去的 RuleSet。"""
    now = _now()
    rs = ruleset.model_copy(update={"version": now})
    with connect(db_path) as conn:
        conn.execute("INSERT INTO audit_rulesets (form_type_id, ruleset_json, updated_at) VALUES (?, ?, ?)"
                     " ON CONFLICT(form_type_id) DO UPDATE SET ruleset_json=excluded.ruleset_json,"
                     " updated_at=excluded.updated_at", (form_id, rs.model_dump_json(), now))
    return rs


def rule_counts(db_path: Path | str | None = None) -> dict[int, int]:
    """每個表單種類有幾條審核規則（含停用的）。"""
    from .audit.models import RuleSet
    with connect(db_path) as conn:
        rows = conn.execute("SELECT form_type_id, ruleset_json FROM audit_rulesets").fetchall()
    return {r["form_type_id"]: len(RuleSet.model_validate_json(r["ruleset_json"]).rules) for r in rows}
