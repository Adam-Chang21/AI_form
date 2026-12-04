"""LLM 呼叫介面（docs/llm_design.md 第 3 節）。

每次只問一個小問題，回答以 JSON Schema 限制格式。
AI 階段是必要流程：連不上模型、逾時、模型不存在時拋出 LLMUnavailableError，由介面顯示錯誤；
只有單題回應格式錯誤時回傳 None，該題保留規則結果。
"""
from __future__ import annotations

import base64
import json
import logging
import urllib.error
import urllib.request
from typing import Callable, Protocol

from ..config import section

log = logging.getLogger(__name__)


class LLMUnavailableError(RuntimeError):
    """AI 階段無法完成：連不上模型、逾時、模型不存在，或設定錯誤。"""


class LLMClient(Protocol):
    model: str

    def ask(self, prompt: str, schema: dict, system: str | None = None, image: bytes | None = None) -> dict | None:
        """回傳符合 schema 的 dict；回應格式錯誤回傳 None；連不上或逾時拋出 LLMUnavailableError。
        system：系統訊息（審核階段用；建立階段只送一則 user 訊息）。image：附圖（PNG），建立階段的局部放大圖。"""
        ...


class OllamaClient:
    """本機 Ollama（POST /api/chat）。temperature 0 + seed 0：同樣的輸入得到同樣的輸出。"""

    def __init__(self, endpoint: str, model: str, timeout_s: float = 60, num_ctx: int = 2048,
                 num_predict: int = 1024):
        self.endpoint = endpoint.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s
        self.num_ctx = num_ctx
        self.num_predict = num_predict      # 輸出長度上限；yes／no 約 10 tokens 就結束，上限只影響要列出選項的問題
        self._memo: dict[tuple[str, str], dict] = {}

    def ask(self, prompt: str, schema: dict, system: str | None = None, image: bytes | None = None) -> dict | None:
        key = (system or "", prompt, json.dumps(schema, sort_keys=True), image or b"")
        if key in self._memo:
            return self._memo[key]
        user = {"role": "user", "content": prompt}
        if image:
            user["images"] = [base64.b64encode(image).decode("ascii")]
        messages = ([{"role": "system", "content": system}] if system else []) + [user]
        body = {"model": self.model, "stream": False, "think": False, "keep_alive": "10m", "format": schema,
                "messages": messages,
                "options": {"temperature": 0, "seed": 0, "num_ctx": self.num_ctx,
                             "num_predict": self.num_predict}}
        try:
            req = urllib.request.Request(self.endpoint + "/api/chat", json.dumps(body).encode("utf-8"),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=self.timeout_s) as r:
                content = json.loads(r.read())["message"]["content"]
        except urllib.error.HTTPError as e:      # 例如模型沒下載（404）
            detail = e.read().decode("utf-8", "replace")[:200]
            raise LLMUnavailableError(f"AI 模型回應錯誤（{self.endpoint}，模型 {self.model}）："
                                      f"HTTP {e.code} {detail}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise LLMUnavailableError(f"連不上 AI 模型（{self.endpoint}，模型 {self.model}）：{e}。"
                                      "請確認 Ollama 已啟動且模型已下載") from e
        except (KeyError, ValueError) as e:
            log.warning("LLM 回應無法解析：%s", e)
            return None
        out = _parse(content, schema)
        if out is None:
            # format 已強制輸出符合 schema；temperature 0 時重試只會得到同樣的回答，所以不重試
            log.warning("LLM 回應不符格式：%r", content[:200])
            return None
        self._memo[key] = out
        return out


class FakeClient:
    """單元測試用：依 prompt 回傳預先決定的回答，並記錄每次的 prompt。"""

    model = "fake"

    def __init__(self, answer: Callable[[str], dict | None | Exception]):
        self.answer = answer          # 回傳 Exception 時改為拋出（模擬連不上模型）
        self.prompts: list[str] = []
        self.systems: list[str | None] = []
        self.images: list[bytes | None] = []

    def ask(self, prompt: str, schema: dict, system: str | None = None, image: bytes | None = None) -> dict | None:
        self.prompts.append(prompt)
        self.systems.append(system)
        self.images.append(image)
        out = self.answer(prompt)
        if isinstance(out, Exception):
            raise out
        return None if out is None else _parse(json.dumps(out), schema)


def _parse(content: str, schema: dict) -> dict | None:
    """只檢查本專案用到的 schema 形式：object + 必填欄位 + enum + 陣列。"""
    try:
        out = json.loads(content)
    except ValueError:
        return None
    if not isinstance(out, dict):
        return None
    for name in schema.get("required", []):
        if name not in out:
            return None
    for name, spec in schema.get("properties", {}).items():
        if name in out and "enum" in spec and out[name] not in spec["enum"]:
            return None
        if name in out and spec.get("type") == "array" and not isinstance(out[name], list):
            return None
    return out


def get_client(cfg: dict | None = None) -> LLMClient:
    c = section("llm", cfg)
    if c.get("provider", "ollama") != "ollama":
        raise LLMUnavailableError(f"不支援的 llm.provider：{c.get('provider')}")
    return OllamaClient(c.get("endpoint", "http://127.0.0.1:11434"), c.get("model", "qwen3.5:4b"),
                        timeout_s=c.get("timeout_s", 60), num_ctx=c.get("num_ctx", 2048),
                        num_predict=c.get("num_predict", 1024))
