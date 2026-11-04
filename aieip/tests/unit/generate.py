"""單元測試資料產生器：以 python-docx、openpyxl、reportlab 產生測試用範本。

每份測試資料只測一個情況。執行 `python -m aieip.tests.unit.generate` 可重新產生到本目錄；
測試時由 conftest.py 自動產生。
"""
from __future__ import annotations

import io
from pathlib import Path

HERE = Path(__file__).resolve().parent

# PDF 測試需要可內嵌的中文 TrueType 字型（reportlab 內建的 CID 字型無法被正確讀回文字）
CJK_FONT_CANDIDATES = [
    ("C:/Windows/Fonts/kaiu.ttf", 0),
    ("C:/Windows/Fonts/msjh.ttc", 0),
    ("C:/Windows/Fonts/mingliu.ttc", 0),
    ("/usr/share/fonts/truetype/arphic/uming.ttc", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", 0),
    ("/System/Library/Fonts/PingFang.ttc", 0),
]
WINGDINGS_CANDIDATES = ["C:/Windows/Fonts/wingding.ttf"]


def find_cjk_font() -> tuple[str, int] | None:
    for path, idx in CJK_FONT_CANDIDATES:
        if Path(path).exists():
            return path, idx
    return None


# ================================================================ Word

def _docx():
    import docx
    return docx.Document()


def _add_sym(paragraph, font: str, char_hex: str):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    run = paragraph.add_run()
    sym = OxmlElement("w:sym")
    sym.set(qn("w:font"), font)
    sym.set(qn("w:char"), char_hex)
    run._r.append(sym)
    return run


def make_docx_merge(path: Path) -> None:
    """3 列 × 4 欄：第 0 列橫向合併 4 欄；第 1～2 列第 0 欄縱向合併；(1,1)～(2,3) 合併。"""
    d = _docx()
    t = d.add_table(rows=4, cols=4)
    t.style = "Table Grid"
    a = t.cell(0, 0).merge(t.cell(0, 3))
    a.text = "請假單"
    t.cell(1, 0).text = "姓名"
    t.cell(1, 2).text = "部門"
    v = t.cell(2, 0).merge(t.cell(3, 0))
    v.text = "事由"
    t.cell(2, 1).merge(t.cell(3, 3))
    d.save(str(path))


def make_docx_order(path: Path) -> None:
    d = _docx()
    d.add_paragraph("請假單")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text = "姓名"
    d.add_paragraph("注意事項：請於三日前提出")
    t2 = d.add_table(rows=1, cols=2)
    t2.cell(0, 0).text = "簽章"
    d.save(str(path))


def make_docx_underline(path: Path) -> None:
    d = _docx()
    p = d.add_paragraph()
    p.add_run("姓名：")
    r = p.add_run("        ")
    r.underline = True
    p.add_run("  電話：")
    r2 = p.add_run("\t")
    r2.underline = True
    d.save(str(path))


def make_docx_symbol(path: Path) -> None:
    d = _docx()
    p = d.add_paragraph()
    p.add_run("性別：")
    _add_sym(p, "Wingdings", "F0A8")
    p.add_run("男 ")
    r = p.add_run("\u00a8")        # 以 Wingdings 字型輸入的一般碼位
    r.font.name = "Wingdings"
    p.add_run("女")
    d.save(str(path))


def make_docx_nested(path: Path) -> None:
    d = _docx()
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text = "附件"
    inner = t.cell(0, 1).add_table(rows=1, cols=2)
    inner.cell(0, 0).text = "內層A"
    inner.cell(0, 1).text = "內層B"
    d.save(str(path))


def make_docx_leave(path: Path) -> None:
    """整合用：一般請假單。"""
    d = _docx()
    d.add_paragraph("員工請假單")
    t = d.add_table(rows=5, cols=4)
    t.style = "Table Grid"
    t.cell(0, 0).text = "姓名"
    t.cell(0, 2).text = "部門"
    t.cell(1, 0).text = "假別"
    t.cell(1, 1).merge(t.cell(1, 3)).text = "□事假 □病假 □特休 □其他____"
    t.cell(2, 0).text = "請假期間"
    t.cell(2, 1).merge(t.cell(2, 3)).text = "  年  月  日 至   年  月  日"
    t.cell(3, 0).text = "請假天數"
    t.cell(3, 2).text = "代理人"
    t.cell(4, 0).text = "申請人簽章"
    t.cell(4, 2).text = "主管核准"
    p = d.add_paragraph()
    p.add_run("□ 本人已詳閱請假規定")
    d.save(str(path))


# ================================================================ Excel

def _thin_border():
    from openpyxl.styles import Border, Side
    s = Side(style="thin")
    return Border(left=s, right=s, top=s, bottom=s)


def make_xlsx_merge(path: Path) -> None:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "請假單"
    ws["A1"] = "請假單"
    ws.merge_cells("A1:D1")
    ws["A2"] = "姓名"
    ws["C2"] = "部門"
    ws["A3"] = "事由"
    ws.merge_cells("A3:A4")
    ws.merge_cells("B3:D4")
    wb.save(str(path))


def make_xlsx_border(path: Path) -> None:
    """值在 B2:C2，D3 為被框線包圍的空白格，F8 只有填色（無框線） → 範圍應為 B2:D3。"""
    import openpyxl
    from openpyxl.styles import PatternFill
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["B2"] = "姓名"
    ws["C2"] = "電話"
    ws["D3"].border = _thin_border()
    ws["F8"].fill = PatternFill("solid", fgColor="FFFF00")
    wb.save(str(path))


def make_xlsx_hidden(path: Path) -> None:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "表單"
    ws["A1"] = "姓名"
    hidden = wb.create_sheet("代碼表")
    hidden["A1"] = "內部用"
    hidden.sheet_state = "hidden"
    wb.save(str(path))


def make_xlsx_print_area(path: Path) -> None:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "姓名"
    ws["B1"] = ""
    ws["H20"] = "列印範圍外"
    ws.print_area = "A1:C3"
    wb.save(str(path))


def make_xlsx_values(path: Path) -> None:
    import datetime as dt
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = dt.date(2024, 3, 5)
    ws["A1"].number_format = "yyyy/mm/dd"
    ws["B1"] = 1234.5
    ws["C1"] = 42
    ws["D1"] = "=B1+C1"          # openpyxl 寫入的公式沒有快取值
    wb.save(str(path))


def make_xlsx_symbol(path: Path) -> None:
    import openpyxl
    from openpyxl.styles import Font
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "性別"
    ws["B1"] = "\u00a8男 \u00a8女"
    ws["B1"].font = Font(name="Wingdings")
    wb.save(str(path))


def make_xlsx_leave(path: Path) -> None:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "費用報銷"
    ws["A1"] = "費用報銷單"
    ws.merge_cells("A1:D1")
    ws["A2"] = "申請人"
    ws["C2"] = "申請日期"
    ws["A4"] = "日期"
    ws["B4"] = "項目"
    ws["C4"] = "金額"
    ws["D4"] = "備註"
    for r in range(2, 9):
        for c in "ABCD":
            ws[f"{c}{r}"].border = _thin_border()
    ws["A3"].border = _thin_border()
    ws["A9"] = "合計"
    ws["A9"].border = _thin_border()
    ws["B9"].border = _thin_border()
    wb.save(str(path))


# ================================================================ PDF（reportlab）

class PdfWriter:
    """以 reportlab 繪製文字與線條，模擬 Office 匯出的 PDF 結構。座標以 top 為準（向下）。"""

    def __init__(self, path: Path, size=(595.0, 842.0)):
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen import canvas

        font = find_cjk_font()
        if font is None:
            raise RuntimeError("找不到中文 TrueType 字型")
        if "CJK" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("CJK", font[0], subfontIndex=font[1]))
        self.w, self.h = size
        self.c = canvas.Canvas(str(path), pagesize=size)
        self.c.setCreator("Microsoft® Word")

    def text(self, x: float, top: float, s: str, size: float = 12, font: str = "CJK"):
        self.c.setFont(font, size)
        self.c.drawString(x, self.h - top - size * 0.88, s)

    def hline(self, x0: float, x1: float, y: float, width: float = 0.5, as_rect: bool = True):
        """Word 匯出的框線多半是細長的填滿矩形。"""
        if as_rect:
            self.c.rect(x0, self.h - y - width / 2, x1 - x0, width, stroke=0, fill=1)
        else:
            self.c.setLineWidth(width)
            self.c.line(x0, self.h - y, x1, self.h - y)

    def vline(self, x: float, y0: float, y1: float, width: float = 0.5, as_rect: bool = True):
        if as_rect:
            self.c.rect(x - width / 2, self.h - y1, width, y1 - y0, stroke=0, fill=1)
        else:
            self.c.setLineWidth(width)
            self.c.line(x, self.h - y0, x, self.h - y1)

    def box(self, x0: float, top: float, x1: float, bottom: float):
        self.c.setLineWidth(0.5)
        self.c.rect(x0, self.h - bottom, x1 - x0, bottom - top, stroke=1, fill=0)

    def grid(self, xs: list[float], ys: list[float], skip_v: set = frozenset(), skip_h: set = frozenset()):
        """畫表格：每個儲存格一段線（Office 會把框線拆成每格一段）。
        skip_v：{(垂直線索引, 列索引)} 不畫；skip_h：{(水平線索引, 欄索引)} 不畫。"""
        for k, y in enumerate(ys):
            for j in range(len(xs) - 1):
                if (k, j) not in skip_h:
                    self.hline(xs[j], xs[j + 1], y)
        for k, x in enumerate(xs):
            for i in range(len(ys) - 1):
                if (k, i) not in skip_v:
                    self.vline(x, ys[i], ys[i + 1])

    def new_page(self):
        self.c.showPage()

    def save(self):
        self.c.save()


def make_pdf_table(path: Path) -> None:
    """3 列 × 4 欄表格，第 0 列合併整列（標題），(2,1)～(2,3) 合併；細長填滿矩形繪製框線。"""
    w = PdfWriter(path)
    xs = [72, 172, 272, 372, 472]
    ys = [100, 130, 160, 190]
    skip_v = {(1, 0), (2, 0), (3, 0), (2, 2), (3, 2)}
    w.grid(xs, ys, skip_v=skip_v)
    w.text(240, 108, "請假單")
    w.text(80, 138, "姓名")
    w.text(280, 138, "部門")
    w.text(80, 168, "事由")
    w.save()


def make_pdf_underline(path: Path) -> None:
    """Word「底線格式」的空白匯出後變成畫出來的水平線；文字層只有標籤。"""
    w = PdfWriter(path)
    w.text(72, 100, "姓名：")
    w.hline(110, 220, 112.5, width=0.6)
    w.text(240, 100, "電話：")
    w.hline(278, 400, 112.5, width=0.6)
    w.text(72, 150, "加底線的標題")
    w.hline(72, 150, 162.5, width=0.6)       # 文字底線（上方有文字），不是填寫區
    w.save()


def make_pdf_excel_bottom(path: Path) -> None:
    """Excel 中只設定下框線的儲存格：一條孤立的水平線，左側同一高度有標籤。"""
    w = PdfWriter(path)
    w.c.setCreator("Microsoft® Excel® for Microsoft 365")
    w.text(72, 100, "申請人")
    w.hline(150, 300, 116, width=0.5, as_rect=False)
    w.save()


def make_pdf_checkbox(path: Path) -> None:
    """選項：□ 字元與繪製的小正方形各一種。"""
    w = PdfWriter(path)
    w.text(72, 100, "性別：□男 □女")
    w.text(72, 150, "婚姻：")
    w.box(112, 151, 122, 161)
    w.text(124, 150, "已婚")
    w.box(160, 151, 170, 161)
    w.text(172, 150, "未婚")
    w.save()


def make_pdf_wingdings(path: Path) -> bool:
    """以 Wingdings 字型輸出方框；回傳是否成功產生（需要系統有 wingding.ttf）。"""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    font = next((p for p in WINGDINGS_CANDIDATES if Path(p).exists()), None)
    if font is None:
        return False
    try:
        if "Wingdings" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("Wingdings", font))
    except Exception:
        return False
    w = PdfWriter(path)
    w.text(72, 100, "同意：")
    w.text(110, 100, "\uf0a8", font="Wingdings")
    w.text(124, 100, "是")
    w.text(150, 100, "\uf0a8", font="Wingdings")
    w.text(164, 100, "否")
    w.save()
    return True


def make_pdf_scanned(path: Path) -> None:
    from PIL import Image
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    img = Image.new("RGB", (400, 300), "white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    c = canvas.Canvas(str(path), pagesize=(595, 842))
    c.drawImage(ImageReader(buf), 50, 400, width=400, height=300)
    c.save()


def make_pdf_repeat_header(path: Path) -> None:
    """兩頁：每頁頂端有相同頁首與頁碼；表格表頭在第 2 頁重複出現（Word「標題列重複」）。"""
    w = PdfWriter(path)
    xs = [72, 200, 330, 460]
    for page in range(2):
        w.text(72, 20, "某某公司 內部表單")
        w.text(500, 810, f"第 {page + 1} 頁", size=9)
        ys = [100, 130, 160, 190, 220]
        w.grid(xs, ys)
        w.text(80, 108, "日期")
        w.text(208, 108, "項目")
        w.text(338, 108, "金額")
        if page == 0:
            w.new_page()
    w.save()


def make_pdf_rotated(path: Path) -> None:
    """頁面設定 /Rotate 90（Excel 橫向列印常見）。"""
    from pypdf import PdfReader, PdfWriter as PyWriter
    tmp = path.with_suffix(".tmp.pdf")
    w = PdfWriter(tmp, size=(842, 595))
    w.text(72, 100, "姓名：")
    w.hline(110, 220, 112.5)
    w.save()
    # 直向 MediaBox（595 × 842）＋內容逆轉 90 度＋/Rotate 90：顯示時仍為橫向、文字水平
    from pypdf import Transformation
    from pypdf.generic import RectangleObject
    r = PdfReader(str(tmp))
    out = PyWriter()
    page = out.add_page(r.pages[0])
    page.add_transformation(Transformation((0, 1, -1, 0, 595, 0)))
    page.mediabox = RectangleObject((0, 0, 595, 842))
    page.cropbox = RectangleObject((0, 0, 595, 842))
    page.rotate(90)
    with open(path, "wb") as f:
        out.write(f)
    tmp.unlink()


def make_pdf_leave(path: Path) -> None:
    """整合用：Word 匯出的請假單（表格＋表格外底線）。"""
    w = PdfWriter(path)
    w.text(250, 60, "員工請假單", size=16)
    xs = [72, 172, 272, 372, 472]
    ys = [100, 130, 160, 190]
    w.grid(xs, ys, skip_v={(2, 1), (3, 1)})
    w.text(80, 108, "姓名")
    w.text(280, 108, "部門")
    w.text(80, 138, "假別")
    w.text(180, 138, "□事假 □病假 □特休")
    w.text(80, 168, "請假天數")
    w.text(280, 168, "代理人")
    w.text(72, 230, "申請人簽章：")
    w.hline(146, 300, 242.5)
    w.save()


DOCX = {
    "docx_merge.docx": make_docx_merge,
    "docx_order.docx": make_docx_order,
    "docx_underline.docx": make_docx_underline,
    "docx_symbol.docx": make_docx_symbol,
    "docx_nested.docx": make_docx_nested,
    "docx_leave.docx": make_docx_leave,
}
XLSX = {
    "xlsx_merge.xlsx": make_xlsx_merge,
    "xlsx_border.xlsx": make_xlsx_border,
    "xlsx_hidden.xlsx": make_xlsx_hidden,
    "xlsx_print_area.xlsx": make_xlsx_print_area,
    "xlsx_values.xlsx": make_xlsx_values,
    "xlsx_symbol.xlsx": make_xlsx_symbol,
    "xlsx_leave.xlsx": make_xlsx_leave,
}
PDF = {
    "pdf_table.pdf": make_pdf_table,
    "pdf_underline.pdf": make_pdf_underline,
    "pdf_excel_bottom.pdf": make_pdf_excel_bottom,
    "pdf_checkbox.pdf": make_pdf_checkbox,
    "pdf_repeat_header.pdf": make_pdf_repeat_header,
    "pdf_rotated.pdf": make_pdf_rotated,
    "pdf_leave.pdf": make_pdf_leave,
}
PDF_NO_FONT = {
    "pdf_scanned.pdf": make_pdf_scanned,
}


def generate_all(out_dir: Path = HERE) -> dict[str, bool]:
    """產生全部測試資料，回傳 {檔名: 是否產生}。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    done: dict[str, bool] = {}
    for table in (DOCX, XLSX, PDF_NO_FONT):
        for name, fn in table.items():
            fn(out_dir / name)
            done[name] = True
    has_font = find_cjk_font() is not None
    for name, fn in PDF.items():
        if has_font:
            fn(out_dir / name)
        done[name] = has_font
    done["pdf_wingdings.pdf"] = has_font and make_pdf_wingdings(out_dir / "pdf_wingdings.pdf")
    return done


if __name__ == "__main__":
    for k, v in generate_all().items():
        print(("OK  " if v else "SKIP"), k)
