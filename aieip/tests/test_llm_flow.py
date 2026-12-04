"""實際流程的提示詞（core/llm/prompts.py 第 3 版）必須和 2026-11-28 輸入方式實驗的紀錄逐字相同；改提示詞要重跑實驗。

對照 docs/experiments/2026-11-28-input-methods/requests.jsonl 中選出的問法：
第 12 輪 Q（區塊＋標籤那一列）、第 3 輪 F 與第 13 輪 R（複選、矩陣），
以及第 15 輪不附圖的同樣問法。比對程式在 docs/experiments/2026-12-03-production-flow/check_prompts.py。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT / "docs" / "experiments" / "2026-12-03-production-flow" / "check_prompts.py"


@pytest.mark.skipif(not CHECK.exists(), reason="沒有實驗紀錄")
def test_prompts_match_experiment(capsys):
    spec = importlib.util.spec_from_file_location("check_prompts", CHECK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main() == 0, capsys.readouterr().out[-3000:]
