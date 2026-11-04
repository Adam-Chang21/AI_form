"""parse(path) → Document，依副檔名分派。"""
from __future__ import annotations

import tempfile
from pathlib import Path

from ..ir import Document
from .errors import ParseError

SUPPORTED = {".docx": "docx", ".xlsx": "xlsx", ".pdf": "pdf"}

__all__ = ["parse", "parse_bytes", "ParseError", "SUPPORTED", "source_format_of"]


def source_format_of(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED:
        raise ParseError(f"不支援的檔案格式「{ext or filename}」，請上傳 .docx、.xlsx 或 .pdf")
    return SUPPORTED[ext]


def parse(path: Path | str) -> Document:
    path = Path(path)
    fmt = source_format_of(path.name)
    try:
        if fmt == "docx":
            from .docx_parser import parse_docx
            return parse_docx(path)
        if fmt == "xlsx":
            from .xlsx_parser import parse_xlsx
            return parse_xlsx(path)
        from .pdf_parser import parse_pdf
        return parse_pdf(path)
    except ParseError:
        raise
    except Exception as e:  # 壞檔、加密檔等
        raise ParseError(f"無法解析檔案「{path.name}」：{e}") from e


def parse_bytes(data: bytes, filename: str) -> Document:
    """解析記憶體中的檔案（Streamlit 上傳、SQLite 中的範本原檔）。"""
    suffix = Path(filename).suffix.lower()
    source_format_of(filename)
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / f"template{suffix}"
        p.write_bytes(data)
        return parse(p)
