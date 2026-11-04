# AIEIP — 表單範本建立階段 MVP（v0.6）

依 `plan.md` 實作：上傳空白範本（Word / Excel / PDF）→ 解析成 Document IR → 啟發式偵測欄位 → 覆核介面修正 → 存入 SQLite。

## 安裝與執行

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS / Linux：source .venv/bin/activate
pip install -e .[dev]

streamlit run aieip/app/streamlit_app.py     # 開啟介面
pytest                                       # 單元測試
python -m aieip.tests.unit.generate          # 重新產生單元測試資料（測試時也會自動產生）
```

資料庫預設在 `data/aieip.db`（`aieip/config.toml` 的 `store.db_path`）。所有閾值集中在 `aieip/config.toml`。

## 模組

| 路徑 | 內容 |
|---|---|
| `aieip/core/ir.py` | Document IR（Table / Cell / Paragraph / BlankSpan / Document） |
| `aieip/core/parsers/` | `parse(path)` 依副檔名分派；`docx_parser`、`xlsx_parser`、`pdf_parser`、`pdf_geometry`（線條整理、表格重建）、`pdf_symbols`（Wingdings 對照表） |
| `aieip/core/text_utils.py` | 冒號統一、`is_blank`、標籤整理 |
| `aieip/core/detect/` | `detect_fields(doc)`：`classify`（儲存格分類）、`table_rules`（T1～T4）、`inline_rules`（I1～I5）、`type_infer`、`llm_hooks`（LLM-H1～H4，本版為空實作）、合併與去重 |
| `aieip/core/models.py` | `FieldCandidate`、`Location`、`Anchor` |
| `aieip/core/schema.py` | `Field`、`FormSchema`、`build_schema`、`validate_schema` |
| `aieip/core/store.py` | SQLite 存取：`save_form_type / load_form_type / list_form_types / delete_form_type` |
| `aieip/app/` | Streamlit：表單種類清單、上傳與命名、欄位覆核；`preview.py`（Word/Excel 以 HTML 重繪、PDF 頁面圖片＋標示框） |
| `aieip/tests/` | `test_parsers.py`、`test_detect.py`、`test_schema.py`；`unit/generate.py` 以程式產生測試資料 |

## 與規格的差異與補充

- **PDF 表格重建**：未呼叫 pdfplumber `find_tables`，改以自行整理的線段做「相交分群 → 格線 → 依邊線判斷合併」（規格 4.4.3 第 2～5 步），因為合併儲存格判斷本來就需要這些線段；結果涵蓋 `find_tables` 的情況，另可處理 1×1 外框與不規則外形。
- **儲存格分類**多一類 `static`（純數字，例如明細表項次 1、2、3），讓 T3 能接受「項次」欄。
- **I1 延伸**：PDF 繪製底線（BlankSpan）左側若是沒有冒號的標籤（Excel 常見的「申請人」＋下框線），也產生 I1 欄位。
- **I4**：「年 月 日」之間至少要有填寫空間，避免把「出生年月日」標籤誤判為日期；兩個日期以「至」相連時標籤加上（起）（迄）。
- **型別推斷**：除規格關鍵字外，常見文字標籤（姓名、地址、部門…）視為確定的 `text`，不標示「型別不確定」。
- **資料模型補充欄位**：`Cell.nested`、`Table.repeated_header`、`Paragraph.char_x`（計算行內欄位 bbox）、`Document.page_sizes`（驗證手動框選範圍）、`Field.note`／`blank_rows`（備註與明細表空白列數，重新開啟時一致）。`Location.block` 允許 `None`，供 PDF 手動框選的頁面區域使用。
- **欄位代號**：明細表子欄位為 `f03_01`、`f03_02`…
- 單元測試的 PDF 以 reportlab 產生，需要系統中的中文 TrueType 字型（Windows 的標楷體／微軟正黑體等）；找不到時這些測試會略過。

## 待確認事項（plan.md 第 12 節）

1. 明細表：目前已實作 T3 與 `detail_table`；若確認不會出現，將 `config.toml` 的 `detect.enable_detail_table` 設為 `false`。
2. 一個表單種類對應一份範本（本版假設）。
