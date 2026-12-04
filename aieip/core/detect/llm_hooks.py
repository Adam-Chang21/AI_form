"""【LLM-H2～H4】呼叫點（規格第 9 節）。完整設計見 docs/llm_design.md。

AI 階段是流程必要的一部分，不可關閉。連不上模型、逾時時拋出 LLMUnavailableError（由介面顯示錯誤）；
單題回應格式錯誤時，該題保留規則結果。
- 已實作（core/llm/review.py）：勾選矩陣合併、規則不確定的欄位是否啟用、能不能複選。
- 型別不問：試過的問法在標準答案上都是改錯多於改對（最近一次 2026-12-03），型別照規則判斷。
- 找漏掉的欄位（暫不做）、必填建議（待實驗）尚未實作，回傳「不做任何修改」的結果；先依 docs/llm_design.md 第 7.2 節實驗，有幫助才寫進程式。
- 欄位不另外命名：欄位就是範本上的原文，審核規則用流水號指欄位。
"""
from __future__ import annotations

from ..config import section
from ..ir import Document
from ..models import FieldCandidate


def review_candidates(candidates: list[FieldCandidate], doc: Document, cfg: dict | None = None,
                      client=None, source: bytes | None = None, images=None,
                      progress=None) -> list[FieldCandidate]:
    """【LLM-H2】語意審查：勾選矩陣合併、規則不確定的欄位是否啟用、能不能複選。
    client 可傳入測試用的 FakeClient；省略時依設定檔建立。連不上模型時拋出 LLMUnavailableError。
    source：範本原檔；images：附圖來源，省略時依原檔產生（沒有原檔時只給文字）。"""
    from ..llm import get_client, review
    from ..llm.images import image_source
    client = client or get_client(cfg)
    c = section("llm", cfg)
    if images is None and source is not None and c.get("image", True):
        images = image_source(doc, candidates, source)
    return review(doc, candidates, client, c.get("total_timeout_s", 300), source=source, images=images,
                  progress=progress)


def find_missing_fields(doc: Document, candidates: list[FieldCandidate],
                        cfg: dict | None = None) -> list[FieldCandidate]:
    """【LLM-H3】遺漏欄位補偵測。輸入：MarkItDown 文字＋已偵測欄位；輸出：建議新增的欄位與位置。
    本版回傳空清單，由使用者手動新增。"""
    return []


def suggest_required(form_name: str, fields: list, cfg: dict | None = None) -> set[str]:
    """【LLM-H4】必填建議。輸入：表單名稱＋欄位清單；輸出：建議必填的欄位 id。
    本版回傳空集合（預設全部不必填，由使用者勾選）。"""
    return set()
