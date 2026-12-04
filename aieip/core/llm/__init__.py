"""LLM 輔助判斷（docs/llm_design.md）。規則找位置，LLM 只回答 yes／no 的語意問題。"""
from .client import FakeClient, LLMClient, LLMUnavailableError, OllamaClient, get_client
from .prompts import PROMPT_VERSION
from .review import review

__all__ = ["FakeClient", "LLMClient", "LLMUnavailableError", "OllamaClient", "get_client", "PROMPT_VERSION", "review"]
