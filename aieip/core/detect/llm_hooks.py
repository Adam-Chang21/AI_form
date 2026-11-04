"""【LLM-H1～H4】預留介面（規格第 9 節）。

本版四個函式都存在，但直接回傳「不做任何修改」的結果，讓主流程不需要因為接上 LLM 而改動。
由 config.toml 的 `llm.enabled` 控制；接上模型後改為 true 並實作 `_call_llm()`。

接上時的注意事項：
- 7B 模型能力有限，每次呼叫只處理小而明確的任務。
- 輸出以 JSON Schema 限制格式，並用 Pydantic 驗證；驗證失敗時重試或保留本版的替代結果。
- 所有 LLM 的建議都只是「草稿」，一律經由覆核介面讓使用者確認。
"""
from __future__ import annotations

from ..config import section
from ..ir import Document
from ..models import FieldCandidate


def llm_enabled(cfg: dict | None = None) -> bool:
    return bool(section("llm", cfg).get("enabled", False))


def _call_llm(prompt: str, json_schema: dict, cfg: dict | None = None) -> dict | None:  # pragma: no cover
    """之後接上地端模型（例如 Ollama）。本版不呼叫任何模型。"""
    return None


def suggest_field_ids(labels: list[str], cfg: dict | None = None) -> list[str] | None:
    """【LLM-H1】欄位英文代號命名。輸入：標籤清單；輸出：代號清單。
    回傳 None 表示沿用流水號 f01、f02…"""
    if not llm_enabled(cfg):
        return None
    return None


def infer_types(candidates: list[FieldCandidate], doc: Document | None = None,
                cfg: dict | None = None) -> list[FieldCandidate]:
    """【LLM-H2】不確定欄位（type_uncertain）的型別判斷。輸入：標籤與附近文字；輸出：型別、格式提示。
    本版原樣回傳，由使用者在覆核時修正。"""
    return candidates


def find_missing_fields(doc: Document, candidates: list[FieldCandidate],
                        cfg: dict | None = None) -> list[FieldCandidate]:
    """【LLM-H3】遺漏欄位補偵測。輸入：MarkItDown 文字＋已偵測欄位；輸出：建議新增的欄位與位置。
    本版回傳空清單，由使用者手動新增。"""
    return []


def suggest_required(form_name: str, fields: list, cfg: dict | None = None) -> set[str]:
    """【LLM-H4】必填建議。輸入：表單名稱＋欄位清單；輸出：建議必填的欄位 id。
    本版回傳空集合（預設全部不必填，由使用者勾選）。"""
    return set()
