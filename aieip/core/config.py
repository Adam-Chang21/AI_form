"""設定檔載入（config.toml）。"""
from __future__ import annotations

import copy
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

PACKAGE_DIR = Path(__file__).resolve().parent.parent      # .../aieip
PROJECT_ROOT = PACKAGE_DIR.parent                           # 專案根目錄
DEFAULT_CONFIG_PATH = PACKAGE_DIR / "config.toml"


@lru_cache(maxsize=None)
def _load(path: str) -> dict[str, Any]:
    with open(path, "rb") as f:
        return tomllib.load(f)


def get_config(path: str | Path | None = None) -> dict[str, Any]:
    """回傳設定（深拷貝，呼叫端可自由修改而不影響快取）。"""
    return copy.deepcopy(_load(str(path or DEFAULT_CONFIG_PATH)))


def section(name: str, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg if cfg is not None else get_config()
    return cfg.get(name, {})
