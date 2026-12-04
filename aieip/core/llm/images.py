"""AI 判斷的附圖：範本上這個位置附近的放大畫面（2026-11-28 輸入方式實驗的「較寬的裁法」）。

- Word：用本機 Word 匯出 PDF；欄位位置的找法是在範本上把每個位置塗上獨一的底色，再匯出一次讀回底色的範圍
  （aieip/tools/field_marks.py，需要 Windows 和 Word）。
- PDF：位置直接取自解析結果的座標。
- Excel：目前沒有轉成畫面的方法，只給文字。
第一次需要圖時才產生（沒有要問的題目就不匯出）。匯出失敗時記錄警告、改為只給文字，不中斷 AI 判斷。
裁法和實驗相同：216 dpi；寬至少 380pt（位置寬度加 160pt），位置左邊至少留 120pt；上方多留 70pt、下方 50pt；
表格外的段落用整頁寬；標籤在左邊一格時往左延伸最多 300pt。
"""
from __future__ import annotations

import io
import logging
import tempfile
from pathlib import Path

from ..ir import Document, Paragraph
from ..models import FieldCandidate, Location
from .context import position

log = logging.getLogger(__name__)

SCALE = 3.0          # 216 dpi


def _key(loc: Location) -> tuple:
    return (loc.node, tuple(loc.span) if loc.span else None)


class ImageSource:
    """review() 的附圖來源：給一組候選，回傳位置附近的放大圖（PNG）；找不到位置或沒有畫面時回傳 None。"""

    def __init__(self, doc: Document, cands: list[FieldCandidate], source: bytes):
        self.doc, self.source = doc, source
        self.locs = list({_key(c.location): c.location for c in cands if c.location.node}.values())
        self._ready = False
        self._boxes: dict[tuple, tuple[int, list[float]]] = {}
        self._pdf = None
        self._pages: dict[int, object] = {}

    @property
    def ready(self) -> bool:
        """畫面是否已準備好（Word 範本第一次要圖時才匯出）。"""
        return self._ready

    # ---------------------------------------------------------------- 位置
    def _prepare(self) -> None:
        self._ready = True
        try:
            if self.doc.source_format == "docx":
                self._prepare_docx()
            elif self.doc.source_format == "pdf":
                self._prepare_pdf()
        except Exception as e:          # noqa: BLE001  沒有 Word、匯出失敗：改為只給文字
            log.warning("無法產生範本畫面，AI 判斷改為只給文字：%s", e)
            self._boxes, self._pdf = {}, None

    def _prepare_docx(self) -> None:
        import pdfplumber

        from aieip.tools.field_marks import loc_dict, locate_all
        with tempfile.TemporaryDirectory() as tmp:
            src, clean = Path(tmp) / "template.docx", Path(tmp) / "template.pdf"
            src.write_bytes(self.source)
            found, same = locate_all(src, [loc_dict(self.doc, loc) for loc in self.locs], clean)
            if not same:
                log.warning("塗色版和原樣的版面不同，附圖的位置可能有偏差")
            data = clean.read_bytes()
        self._boxes = {_key(self.locs[i]): b for i, b in found.items()}
        self._pdf = pdfplumber.open(io.BytesIO(data))

    def _prepare_pdf(self) -> None:
        import pdfplumber
        for loc in self.locs:
            page, box = loc.page, loc.bbox
            if box is None:
                w = self.doc.where(loc.node)
                if w is not None and w.cell is not None and w.cell.bbox is not None:
                    page, box = w.page, w.cell.bbox
                elif w is not None and isinstance(w.node, Paragraph) and w.node.bbox is not None:
                    page, box = w.page, w.node.bbox
            if page is not None and box is not None:
                self._boxes[_key(loc)] = (page, list(box))
        self._pdf = pdfplumber.open(io.BytesIO(self.source))

    # ---------------------------------------------------------------- 裁圖
    def _page_image(self, pno: int):
        if pno not in self._pages:
            self._pages[pno] = self._pdf.pages[pno].to_image(resolution=72 * SCALE).original.convert("RGB")
        return self._pages[pno]

    def __call__(self, cells: list[FieldCandidate]) -> bytes | None:
        if not self._ready:
            self._prepare()
        if self._pdf is None:
            return None
        hits = [self._boxes.get(_key(c.location)) for c in cells]
        hits = [h for h in hits if h]
        if not hits:
            return None
        pno = hits[0][0]
        x0, top = min(h[1][0] for h in hits), min(h[1][1] for h in hits)
        x1, bottom = max(h[1][2] for h in hits), max(h[1][3] for h in hits)
        # 勾選矩陣（同一列好幾格）不看位置說明，和實驗相同
        lines = position(self.doc, cells[0], {})["lines"] if len(cells) == 1 else []
        page = self._pdf.pages[pno]
        W, H = float(page.width), float(page.height)
        cx = (x0 + x1) / 2
        w = max(x1 - x0 + 160, 380)
        L, R = max(0, cx - w / 2), min(W, cx + w / 2)
        if R - L < w:                        # 靠邊時往另一側補
            L, R = max(0, R - w), min(W, L + w)
        L = max(0, min(L, x0 - 120))         # 行內欄位的標籤在同一行左邊：左邊至少留 120pt
        if any(x.startswith("要判斷的位置是表格外") for x in lines):
            L, R = 0, W                      # 表格外的段落：標籤在段落開頭，用整頁寬度
        if any("寫在這一格的左邊" in x for x in lines):   # 標籤在左邊：往左延伸，最多 300pt
            L = max(0, min(L, x0 - 300))
            R = min(W, max(R, x1 + 30))
        T, B = max(0, top - 70), min(H, bottom + 50)
        im = self._page_image(pno).crop((int(L * SCALE), int(T * SCALE), int(R * SCALE), int(B * SCALE)))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()


def image_source(doc: Document, cands: list[FieldCandidate], source: bytes) -> ImageSource | None:
    """Word、PDF 範本才有畫面；Excel 回傳 None（只給文字）。"""
    if doc.source_format not in ("docx", "pdf"):
        return None
    return ImageSource(doc, cands, source)
