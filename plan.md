# 表單範本建立階段 MVP 規格（v0.6）

本文件定義「表單範本建立階段」第一個可運作版本的範圍與實作細節，可獨立閱讀與實作。所有需要 LLM 的地方先以程式規則或人工輸入代替，並以 **【LLM-Hx】** 標記，之後依標記處接上模型。

## 0. 背景與名詞

### 0.1 系統背景
這套系統的最終目標，是讓使用者上傳任意一種表單的空白範本，系統自動分析出表單上有哪些欄位；使用者再與系統互動建立審核規則；之後只要上傳依該範本填好的文件，系統就能自動做合規檢查。

整個系統分成兩個階段：
- **建立階段**：每種表單做一次。上傳範本 → 分析欄位 → 使用者覆核欄位 → 建立審核規則。
- **審核階段**：每份填好的文件做一次。從文件中取出各欄位的值 → 依規則檢查 → 輸出結果。

**本文件只涵蓋建立階段的前半段：從上傳範本到欄位覆核完成並儲存。** 審核規則的建立與審核階段不在本文件範圍內。

### 0.2 前提
| 項目 | 內容 |
|---|---|
| 範本格式 | Word（.docx）、Excel（.xlsx）、PDF（.pdf）；只處理電子檔，不處理掃描檔 |
| PDF 來源 | **由 Microsoft Word、Excel 匯出的 PDF**（「另存新檔 → PDF」或「列印 → Microsoft Print to PDF」）。PDF 解析依這類檔案的特性設計（見 4.4.0）；其他軟體產生的 PDF 不保證效果 |
| 範本特性 | 範本**沒有正式的表單欄位**（例如 Word 內容控制項、PDF 表單欄位），只是一般表格、底線、□ 選項等排版，因此欄位必須從排版推斷 |
| 通用性 | 不針對特定範本寫死邏輯，要能處理任何輸入的範本 |
| 表單種類 | 使用者上傳範本時為表單取名（例如「請假單」），名稱不可重複；一個表單種類對應一份範本 |
| 驗收測試 | 以實際文件進行的驗收測試由使用者另行處理，不在本文件範圍內 |
| 開發語言 | Python |
| LLM | 之後將使用地端執行的 7B 等級模型（例如透過 Ollama）；本版不使用 |
| 前端 | 簡易介面即可，使用 Streamlit |

### 0.3 名詞
| 名詞 | 說明 |
|---|---|
| 範本 | 使用者上傳的空白表單檔案 |
| 表單種類 | 一種表單（例如「請假單」），包含名稱、範本原檔與欄位定義 |
| Document IR | 文件中介表示（Intermediate Representation）。把 Word、Excel、PDF 等不同格式統一轉成「表格、儲存格、段落、文字」的共同結構，讓後續處理不必區分原始格式。與 MarkItDown 這類轉成 Markdown 的工具不同，Document IR 保留合併儲存格與精確位置，供程式定位使用 |
| 啟發式規則 | 依經驗歸納出的判斷規則，例如「標籤旁邊的空白格就是填寫格」。速度快、不需要 LLM，大多數情況正確，但遇到特殊排版可能誤判，因此需要使用者覆核 |
| 欄位候選 | 啟發式規則偵測出、尚未經使用者確認的欄位 |
| Form Schema | 表單結構。經使用者覆核確認後的欄位定義，包含每個欄位的名稱、型別、選項、是否必填與在範本中的位置 |
| 覆核 | 使用者檢視系統偵測結果，並修正、新增或刪除欄位的步驟 |
| 【LLM-Hx】 | 預留給 LLM 的介面位置（H1～H4），見第 9 節 |

## 1. 範圍

### 1.1 本版要做到
1. 使用者上傳空白範本（**Word .docx、Excel .xlsx、PDF .pdf**），並為表單種類取名。
2. 系統將範本解析成 Document IR。
3. 系統以啟發式規則偵測欄位，產生 Form Schema 草稿。
4. 使用者在覆核介面檢視、修正、新增、刪除欄位，並對照範本預覽。
5. 確認後將表單種類（名稱、範本原檔、Form Schema）存入 SQLite；之後可重新開啟編輯或刪除。

### 1.2 本版不做
| 項目 | 處理方式 |
|---|---|
| 所有 LLM 功能 | 以程式規則或人工輸入代替，標記【LLM-Hx】 |
| 審核規則的建立 | 後續版本 |
| 掃描版 PDF（沒有文字層） | 上傳時偵測並提示「此 PDF 為掃描檔，目前不支援」 |
| 非 Office 匯出的 PDF | 不特別處理，仍可上傳，但偵測效果不保證 |
| 審核階段（取值、檢查、結果） | 後續版本 |
| 以實際文件進行的驗收測試 | 由使用者另行處理 |
| 使用者帳號、權限 | 不做，單機使用 |

### 1.3 完成標準
- 第 5 節的每條偵測規則、第 4 節的每個解析步驟，都有對應的單元測試並全部通過（第 10 節）。
- 偵測不到或誤判的欄位，都能在覆核介面中手動修正，並正確儲存。
- 儲存後重新開啟，內容與儲存前完全一致。
- 一份 5 頁以內的範本，從解析到完成偵測：Word、Excel 在一般筆電上 3 秒內，PDF 在 5 秒內。

## 2. 操作流程與頁面

```
[表單種類清單] ──新增──▶ [上傳與命名] ──解析＋偵測──▶ [欄位覆核] ──儲存──▶ [表單種類清單]
      │                                                  ▲
      └────────────────────────編輯──────────────────────┘
```

| 頁面 | 內容 |
|---|---|
| 表單種類清單 | 列出已建立的表單種類（名稱、原始檔名、欄位數、更新時間），可新增、編輯、刪除 |
| 上傳與命名 | 上傳範本、輸入表單名稱（不可與既有名稱重複）、按「開始解析」；PDF 若為掃描檔或文字無法正確讀出，在此頁提示。上傳 PDF 時顯示提示：「若有原始 Word / Excel 檔，建議直接上傳原檔，偵測會更準確」 |
| 欄位覆核 | 左側為範本預覽，右側為欄位編輯表格；可儲存或放棄 |

## 3. 模組與介面

```
aieip/
  core/
    ir.py                # Document IR 資料模型
    parsers/
      __init__.py        # parse(path) → Document，依副檔名分派
      docx_parser.py
      xlsx_parser.py
      pdf_parser.py
      pdf_geometry.py    # PDF 線條、框線、表格格線重建
      pdf_symbols.py     # 符號字型（Wingdings 等）字元對照表
    text_utils.py        # 文字正規化、空白判定
    detect/
      __init__.py        # detect_fields(doc) → list[FieldCandidate]
      classify.py        # 儲存格分類
      table_rules.py     # 表格型偵測規則
      inline_rules.py    # 行內樣式偵測規則（底線、□、年月日）
      type_infer.py      # 型別推斷
      llm_hooks.py       # 【LLM-H1～H4】的預留介面，本版為空實作
    schema.py            # Form Schema 資料模型與驗證
    store.py             # SQLite 存取
  app/
    streamlit_app.py
    pages/
      1_表單種類清單.py
      2_上傳與命名.py
      3_欄位覆核.py
    preview.py           # Word、Excel：以 HTML 重繪；PDF：頁面圖片＋標示框
  tests/
    unit/                # 單元測試資料，由開發者以程式產生
    test_parsers.py
    test_detect.py
    test_schema.py
  config.toml
```

主要函式：

```python
def parse(path: Path) -> Document
def detect_fields(doc: Document) -> list[FieldCandidate]
def build_schema(name: str, doc: Document, candidates: list[FieldCandidate]) -> FormSchema
def validate_schema(schema: FormSchema) -> list[str]        # 回傳錯誤訊息，空清單表示通過
def render_preview(doc: Document, schema: FormSchema, source: bytes) -> str | list[Image]
store.save_form_type(name, template_bytes, schema) / load / list / delete
```

## 4. Document IR

### 4.1 資料模型

```python
BBox = tuple[float, float, float, float]   # (x0, top, x1, bottom)，單位為 PDF point

class Cell(BaseModel):
    row: int                 # 0 起算，以展開後的格線為準
    col: int
    rowspan: int = 1
    colspan: int = 1
    text: str                # 原始文字（保留換行）
    paragraphs: list[str]    # 儲存格內的段落，供行內偵測使用
    bbox: BBox | None = None # PDF 專用

class Table(BaseModel):
    kind: Literal["table"] = "table"
    index: int               # 文件中第幾個區塊
    n_rows: int
    n_cols: int
    cells: list[Cell]        # 只存每個合併區域的左上角儲存格
    sheet_name: str | None = None   # Excel 專用
    page: int | None = None         # PDF 專用，0 起算
    bbox: BBox | None = None        # PDF 專用

class Paragraph(BaseModel):
    kind: Literal["paragraph"] = "paragraph"
    index: int
    text: str
    page: int | None = None         # PDF 專用
    bbox: BBox | None = None        # PDF 專用
    blank_spans: list[BlankSpan] = []   # PDF 專用，見 4.4.4

class BlankSpan(BaseModel):          # PDF 中以線條繪製的填寫區
    char_offset: int                 # 插入在段落文字的第幾個字元
    bbox: BBox

class Document(BaseModel):
    source_format: Literal["docx", "xlsx", "pdf"]
    blocks: list[Table | Paragraph]
    warnings: list[str] = []         # 解析時的注意事項，顯示在覆核介面
```

另提供輔助方法：`table.cell_at(row, col)`（回傳涵蓋該座標的儲存格，處理合併）、`table.right_of(cell)`、`table.below(cell)`。

### 4.2 Word 解析（docx_parser.py）
- 依文件順序走訪 `body` 下的 `w:p`（段落）與 `w:tbl`（表格），保持原始順序。
- 合併儲存格需直接讀 XML：
  - 橫向合併：`w:tcPr/w:gridSpan` 的值即 `colspan`。
  - 縱向合併：`w:vMerge w:val="restart"` 為起點，之後同欄的 `w:vMerge`（無 val 或 val="continue"）為延續，累加為 `rowspan`。
- 底線格式：套用「底線」格式的空白字元（`w:u` 加在只含空白的文字段上），轉成等長的底線字元 `_`，讓行內規則 I1 能一致處理。這種寫法在 Word 範本中很常見，匯出 PDF 後會變成畫出來的線（見 4.4.4）。
- 符號字型：以 Wingdings 等符號字型插入的方框（`w:sym` 或符號字型的私有區字元），依 `pdf_symbols.py` 的對照表轉成 `□`。
- 巢狀表格：本版將內層表格的文字併入外層儲存格文字，不另外偵測；在偵測結果中加註「含巢狀表格，請人工確認」。
- 頁首、頁尾、文字方塊：本版忽略。

### 4.3 Excel 解析（xlsx_parser.py）
- 每個可見工作表轉成一個 Table，`sheet_name` 記錄工作表名稱；隱藏工作表略過。
- 讀取 `ws.merged_cells.ranges` 取得合併範圍。
- 儲存格值轉文字：日期依顯示格式轉成字串；數字保留原樣；公式取快取值（`data_only=True`），沒有快取值時保留公式字串並加註。
- 去除工作表四周完全空白的列與欄，但保留**被框線包圍的空白格**（這往往是填寫格）。判斷方式：該格四邊中至少兩邊有框線。
- 若工作表設定了列印範圍，只處理列印範圍內的儲存格，與匯出的 PDF 範圍一致。

### 4.4 PDF 解析（pdf_parser.py、pdf_geometry.py）

PDF 與 Word、Excel 最大的不同是：**PDF 裡沒有「表格」或「儲存格」，只有「某個座標有某些字」與「某個座標有一條線或一個框」**。因此表格、填寫區、核取方塊都必須從幾何資訊重建。使用 `pdfplumber` 讀取文字（含座標）、線段（`lines`）與矩形（`rects`）。

#### 4.4.0 Office 匯出 PDF 的特性
本版的 PDF 範本都由 Word、Excel 匯出，這類檔案有以下特性，解析方式依此設計：

| 項目 | Word 匯出 | Excel 匯出 | 對應處理 |
|---|---|---|---|
| 表格框線 | 以線段或細長的填滿矩形繪製，位置規則、接點整齊 | **只有設定框線的儲存格才有線**；Excel 預設的灰色格線不會印出 | 表格重建以線條為依據（4.4.3）。Excel 中沒有設定框線的區域，在 PDF 裡沒有任何線，無法重建成表格，只能當成段落處理 |
| 合併儲存格 | 合併處不畫中間的線 | 同左 | 依「相鄰格子之間有沒有線」判斷合併 |
| 底線 | 底線字元 `_` 保留為文字；**「底線格式」套在空白上，會變成畫出來的水平線** | 儲存格的下框線常被當成填寫線使用 | 畫出來的線轉成 `BlankSpan`（4.4.4） |
| 核取方塊 | `□`、`☐` 字元正常；**Wingdings 等符號字型的方框會被讀成私有區字元**（例如 U+F0A8、U+F06F） | 同左 | 依對照表轉成 `□`（4.4.5） |
| 中文字型 | 通常內嵌字型子集並附對應表，文字可正確讀出 | 同左 | 前置檢查仍保留亂碼偵測，但須排除符號字型的私有區字元 |
| 文字順序 | 同一行文字可能被拆成多段輸出 | 同左 | 一律依座標重新排序，不依 PDF 內部順序 |

由此可知：**Excel 匯出的 PDF 中，沒有框線的填寫區無法被正確偵測**。上傳 PDF 時應提示「若有原始檔，建議上傳原始檔」，覆核介面也會在偵測到大範圍無框線區域時加入提醒。

#### 4.4.1 前置檢查
| 檢查 | 方式 | 結果 |
|---|---|---|
| 掃描檔 | 所有頁面可擷取的文字字元數合計 < 20，但頁面上有圖片 | 拒絕，提示「此 PDF 為掃描檔，目前不支援」 |
| 文字無法正確讀出 | 排除 `pdf_symbols.py` 對照表內的符號字元後，私有區字元（U+E000～U+F8FF）或 `(cid:` 字樣占比 > 10% | 拒絕，提示「此 PDF 的文字無法正確讀出，建議改上傳原始 Word / Excel 檔」 |
| 已有正式表單欄位 | 以 `pypdf` 讀取 AcroForm 欄位 | 若有，加入 `warnings`：「此 PDF 含正式表單欄位」；本版仍以啟發式偵測為主 |
| 頁面旋轉 | 讀取頁面 `rotation` | 先依旋轉角度換算座標，再進行後續處理（Excel 橫向列印時常見） |

#### 4.4.2 線條整理（pdf_geometry.py）
1. 收集每頁所有線段，以及矩形的四條邊。
2. 依方向分成水平線與垂直線（角度偏差 < 1 度）；斜線忽略。
3. 細長的填滿矩形（高度或寬度 < 2 pt）視為一條線。Word 匯出的表格框線多半是這種形式。
4. 合併重疊或接續的線段：同一方向、位置差 < 1 pt、端點間距 < 2 pt 者合併為一條。Office 會把一條框線拆成每個儲存格一段，需要合併後才能判斷表格範圍。
5. 邊長 6～16 pt、長寬比接近 1 的小正方形矩形，標記為核取方塊，不參與表格重建。Office 匯出的方框通常是字元而非圖形，這一步只是備援。

#### 4.4.3 表格重建
1. 先使用 `pdfplumber` 的 `find_tables`（`vertical_strategy="lines"`、`horizontal_strategy="lines"`）取得表格範圍與儲存格。Office 匯出的框線規則整齊，這個方法通常就足夠。
2. 以表格內所有水平線的 y 座標、垂直線的 x 座標建立格線（相近座標 < 2 pt 合併為同一條）。
3. 每個最小格子檢查四邊是否有實際線段：兩個相鄰格子之間沒有線段，就視為合併，據此計算每個儲存格的 `rowspan`、`colspan`。
4. 將文字字元依中心點座標分配到所屬儲存格，同一格內的文字依行排列，組成 `text` 與 `paragraphs`。
5. 只有外框、內部沒有任何分隔線的矩形（例如 Word 的文字方塊或單格表格），視為 1 × 1 的表格。
6. 跨頁的表格：本版每頁各自視為一個 Table，不合併。Word 的「標題列重複」會讓表頭在每頁重複出現，若下一頁表格的第一列文字與上一頁表格的第一列相同，標記為重複表頭，不重複偵測。

#### 4.4.4 表格外的文字與底線
1. 不在任何表格內的字元，依 y 座標分組成行（同一行的字元垂直位置差 < 字高的一半），每行再依 x 座標排序，作為一個 Paragraph。
2. **繪製的底線**：Word 中套用「底線格式」的空白，匯出後會變成一條畫出來的水平線，文字層裡只剩空白或什麼都沒有。處理方式：
   - 找出不屬於任何表格、長度 ≥ 30 pt 的水平線。
   - 若該線位於某一行文字的基線附近（垂直距離 < 字高），且線的上方沒有文字，就把它記錄為該段落的 `BlankSpan`，`char_offset` 為線段起點在該行文字中的對應位置。
   - 行內偵測規則（5.4 的 I1）會把 `BlankSpan` 視同底線字元處理。
3. **單獨的下框線**：Excel 中只設定下框線的儲存格，匯出後是一條孤立的水平線。若線的左側同一高度有文字（標籤），也視為 `BlankSpan` 處理。
4. 段落依頁碼、再依 y 座標排序，與表格一起組成 `blocks`，保持閱讀順序。

#### 4.4.5 核取方塊與符號字元（pdf_symbols.py）
- `□`、`☐`：直接保留在文字中。
- 符號字型的私有區字元：依對照表轉換。對照表至少包含 Wingdings、Wingdings 2 常用的空白方框、已勾選方框、圓圈選項，例如：

| 字型 | 原始字元 | 轉換為 |
|---|---|---|
| Wingdings | U+F0A8、U+F06F、U+F071 | `□` |
| Wingdings | U+F0FE | `☑` |
| Wingdings 2 | U+F0A3、U+F02A | `□` |
| Wingdings 2 | U+F052、U+F054 | `☑` |
| Wingdings | U+F0A1 | `○` |

  實際碼位需以實際文件確認後補齊，判斷時同時參考字元所屬的字型名稱（`pdfplumber` 字元資料中的 `fontname`），避免誤轉一般字型中的私有區字元。
- 繪製的小正方形（4.4.2 第 5 步）：在其所在位置的文字中插入一個 `□`。
- `○` 也視為選項符號，I2 規則同時接受 `□`、`☐`、`○`。

#### 4.4.6 其他
- 頁首、頁尾：同一位置在多數頁面重複出現的文字視為頁首頁尾，予以忽略。
- 浮水印、旋轉文字：忽略非水平方向的文字。
- 所有閾值（線段合併距離、核取方塊大小、底線最短長度等）集中放在 `config.toml`，以便依實際文件調整。

### 4.5 文字正規化（text_utils.py）
- 統一全形與半形冒號（`：`、`:`）、去除頭尾空白。
- `is_blank(text)`：去除空白、全形空白、底線 `_`、`＿`、點 `．`、`…` 之後為空字串，即視為空白（填寫區）。
- 保留原始文字，正規化結果另存，避免預覽失真。

## 5. 欄位偵測

偵測規則只依賴 Document IR，因此三種格式共用同一套規則；PDF 的差異已在解析時處理完畢（表格重建、繪製底線、符號字元轉換）。

### 5.1 整體步驟

```
Document IR
  ├─ ① 儲存格分類（classify.py）
  ├─ ② 表格型規則（table_rules.py）
  ├─ ③ 行內樣式規則（inline_rules.py）：表格內儲存格與表格外段落都要跑
  ├─ ④ 型別推斷（type_infer.py）
  ├─ ⑤ 合併與去重
  └─ 【LLM-H1～H4】（本版跳過）
        ▼
  list[FieldCandidate]
```

### 5.2 ① 儲存格分類

| 類別 | 判定條件 |
|---|---|
| `blank` | `is_blank(text)` 為真 |
| `label` | 非空白；正規化後長度 ≤ 12 字（可設定）；不是純數字；不含 □；可能以冒號結尾 |
| `inline` | 含行內填寫樣式（底線、□、年月日，見 5.4），由行內規則處理 |
| `title` | 合併後橫跨整列寬度且非空白，或長度 > 12 字的說明文字；不參與欄位偵測 |

### 5.3 ② 表格型規則

| 規則代號 | 樣式 | 判定 | 產生 |
|---|---|---|---|
| T1 | 標籤 → 右側空白 | `label` 儲存格的右鄰（跳過合併延伸）為 `blank` | 一個欄位，位置為右側空白格 |
| T2 | 標籤 → 下方空白 | `label` 右側不是 `blank`，但下方為 `blank`，且該標籤所在列不是表頭列（見 T3） | 一個欄位，位置為下方空白格 |
| T3 | 明細表 | 某列有 ≥ 2 個相鄰 `label`，其下方連續 ≥ 2 列在這些欄位都是 `blank` | 一個「明細表」群組，每個表頭為一個子欄位（見 5.7） |
| T4 | 標籤與填寫區在同一格 | `label` 儲存格本身含冒號且冒號後為空白，例如「申請人：」 | 一個欄位，位置為該儲存格本身 |

規則套用順序：T3 → T1 → T4 → T2。已被前一條規則使用的儲存格不再重複使用。

### 5.4 ③ 行內樣式規則

在表格儲存格的每個段落、以及表格外的段落上執行：

| 規則代號 | 樣式 | 正規表達式（示意） | 產生 |
|---|---|---|---|
| I1 | 標籤＋底線或空白 | `(?P<label>[^：:\s_]{1,12})\s*[：:]\s*(?P<blank>[_＿]{2,}\|　{2,}\|\s{3,})`；PDF 另外將段落的 `BlankSpan` 視為底線 | 文字欄位，位置記錄段落與字元區段（PDF 另記錄 bbox） |
| I2 | 勾選選項 | `[□☐○]\s*(?P<opt>[^□☐○\s]+)` 出現 ≥ 2 次 | 選項欄位；標籤取同一格或左側相鄰標籤格，取不到時取選項前的文字 |
| I3 | 單一核取方塊 | `[□☐]` 只出現 1 次，例如「□ 本人已詳閱說明」 | 核取欄位 |
| I4 | 日期 | `年\s*月\s*日`，或 `\s+/\s+/\s+` | 日期欄位；標籤取前方文字或左側標籤格 |
| I5 | 其他（請說明） | 選項中含「其他」且後面接底線或括號空白 | 在選項欄位外，另產生一個文字欄位「（標籤）＿其他說明」 |

### 5.5 ④ 型別推斷

依標籤關鍵字推斷（I2～I4 已確定型別者不再推斷）：

| 型別 | 標籤關鍵字 |
|---|---|
| `date` | 日期、時間、期間、起日、迄日、生日 |
| `number` | 金額、費用、單價、數量、天數、時數、合計、總計、小計、人數 |
| `signature` | 簽章、簽名、簽核、核章、蓋章；「主管」「核准」若未接「意見」也歸為此類 |
| `text`（附格式提示） | 電話、手機 → `phone`；Email、信箱 → `email`；身分證 → `tw_id` |
| `text` | 其他 |

- 推斷不到的型別一律設為 `text`，並將 `type_uncertain` 設為 `true`，覆核介面中以顏色標示。
- **【LLM-H2】型別判斷**：之後對 `type_uncertain` 的欄位，把標籤與附近文字交給 LLM 判斷型別。本版由使用者在覆核時修正。

### 5.6 ⑤ 合併與去重
- 同一個填寫位置被多條規則命中時，保留優先序較高的規則結果：T3 > I2 > I4 > T1 > T4 > I1 > T2 > I3。
- 標籤重複（例如兩個「日期」）時，依出現順序在顯示名稱後加上「（2）」「（3）」，並在偵測依據中註明。
- PDF 跨頁重複的表頭（4.4.3 第 6 步）不產生重複欄位。
- **欄位代號（id）**：本版依出現順序產生 `f01`、`f02`……
  - **【LLM-H1】欄位命名**：之後由 LLM 依標籤產生英文代號（例如 `applicant`、`start_date`）。代號只供系統內部使用，使用者看到的一律是標籤，因此本版用流水號不影響使用。
- **必填**：本版預設全部為「否」，由使用者勾選。
  - **【LLM-H4】必填建議**：之後由 LLM 依標籤與表單性質建議哪些欄位應為必填，使用者確認。
- **【LLM-H3】遺漏欄位補偵測**：之後將 MarkItDown 轉出的文件文字與已偵測欄位清單交給 LLM，請它指出可能遺漏的欄位，以「建議新增」的方式出現在覆核介面。本版由使用者手動新增。對 Excel 匯出、沒有框線的 PDF 區域，這個功能的幫助最明顯。

### 5.7 明細表（列數不固定的區塊）
- 明細表指的是像費用報銷單「多筆費用明細」這類區塊：有一列表頭（日期、項目、金額……），下方有多列空白讓人逐筆填寫，填寫者也可能自行增減列數。
- 本版只做到**偵測與覆核**：T3 偵測出的明細表以一個 `detail_table` 欄位呈現，含子欄位清單（每個表頭一個子欄位，各自推斷型別）與範本中的空白列數。
- 填好的文件中明細表如何取值（例如填寫者增加列數），留待審核階段設計。
- 若確認範本中不會出現明細表，此規則可停用。

### 5.8 偵測結果資料模型

```python
class FieldCandidate(BaseModel):
    label: str
    type: FieldType                    # text / number / date / choice / checkbox / signature / detail_table
    type_uncertain: bool = False
    format_hint: str | None = None     # phone / email / tw_id
    options: list[str] = []
    multiple: bool = False
    location: Location
    anchor: Anchor | None
    detected_by: str                   # 規則代號，例如 "T1"
    note: str | None = None            # 例如「含巢狀表格，請人工確認」
    children: list["FieldCandidate"] = []   # 明細表子欄位

class Location(BaseModel):
    block: int                         # Document.blocks 的索引
    row: int | None = None             # 表格才有
    col: int | None = None
    paragraph: int | None = None       # 儲存格內第幾段，或表格外段落
    span: tuple[int, int] | None = None    # 行內樣式在段落中的字元區段
    page: int | None = None            # PDF 專用
    bbox: BBox | None = None           # PDF 專用，填寫區在頁面上的範圍

class Anchor(BaseModel):
    label_text: str
    direction: Literal["right", "below", "same_cell", "inline"]
```

- `location` 記錄填寫位置的精確座標。PDF 額外記錄頁碼與 bbox，供預覽標示，也供之後處理填好的 PDF 時，直接依座標範圍取出填寫的文字。
- `anchor` 記錄「從哪個標籤、往哪個方向找」。之後處理填好的文件時，若表格列數被增減導致座標偏移，可以改用標籤重新定位。

## 6. Form Schema

```python
class Field(BaseModel):
    id: str                  # 本版為 f01、f02…（【LLM-H1】之後改為英文代號）
    label: str
    type: FieldType
    format_hint: str | None
    options: list[str] = []
    multiple: bool = False
    required: bool = False
    location: Location
    anchor: Anchor | None
    detected_by: str         # 規則代號，或 "manual"（使用者手動新增）
    children: list["Field"] = []

class FormSchema(BaseModel):
    schema_version: int = 1
    name: str
    source_format: Literal["docx", "xlsx", "pdf"]
    source_filename: str
    fields: list[Field]
```

`validate_schema` 檢查項目：
- 表單名稱不可空白，且不可與其他表單種類重複。
- 每個欄位的標籤不可空白；id 不可重複。
- `choice` 型別至少要有 2 個選項。
- `detail_table` 至少要有 1 個子欄位。
- 位置必須存在於 Document IR 中（防止手動輸入錯誤座標）；PDF 手動框選的 bbox 必須在頁面範圍內。

## 7. 欄位覆核介面

### 7.1 版面
- **左側：範本預覽**（`preview.py`）
  - **Word、Excel**：依 Document IR 以 HTML 重繪表格與段落，保留合併儲存格。每個儲存格角落顯示座標，例如「T1-R2-C3」（表格 1、第 2 列、第 3 欄），方便手動新增欄位時填寫位置。
  - **PDF**：將每一頁轉成圖片（`pdfplumber` 的 `page.to_image()`，底層為 `pypdfium2`），在圖片上以半透明框標示每個欄位的 bbox 與編號；可切換顯示「重建出的表格格線」，方便判斷問題出在表格重建還是欄位判斷。
  - 已偵測的填寫位置以底色或框線標示，並顯示欄位編號；型別不確定的欄位用另一種顏色。
- **右側：欄位編輯表格**（`st.data_editor`）

| 欄位 | 可編輯 | 說明 |
|---|---|---|
| 編號 | 否 | 對應預覽中的編號 |
| 啟用 | 是 | 取消勾選代表誤判，儲存時不納入 |
| 標籤 | 是 | |
| 型別 | 是 | 下拉選單 |
| 格式 | 是 | 下拉選單：無、電話、Email、身分證 |
| 選項 | 是 | 以頓號或逗號分隔；僅 `choice` 型別使用 |
| 多選 | 是 | 僅 `choice` 型別使用 |
| 必填 | 是 | |
| 位置 | 否 | 例如「T1-R2-C3」；PDF 顯示為「第 1 頁 T1-R2-C3」或「第 1 頁 段落 5」 |
| 偵測依據 | 否 | 例如「T1：標籤右側空白格」「手動新增」 |
| 備註 | 否 | 例如「型別不確定」「含巢狀表格」 |

- 明細表以一列呈現，點選後在下方展開子欄位編輯表格。
- 解析時的注意事項（`Document.warnings`）顯示在頁面上方，例如「此頁有大範圍沒有框線的區域，可能有欄位未被偵測，建議上傳原始 Excel 檔」。
- 【LLM-H3】接上後，「建議新增」的欄位會以另一個區塊列出，可一鍵加入。

### 7.2 手動新增欄位
- 按「新增欄位」，填寫標籤、型別，以及位置：
  - **Word、Excel，以及 PDF 中已重建的表格**：從下拉選單選擇表格、列、欄，或選擇段落。
  - **PDF 中沒有被重建成表格的區域**：選擇頁碼，再輸入或調整一個矩形範圍（以預覽圖上的座標表示）。Streamlit 原生元件無法直接在圖片上拖拉框選，本版先以數字輸入搭配即時預覽；若需要拖拉框選，可另行評估第三方元件。
- 系統依位置自動推算 `anchor`（取該位置左側或上方最近的 `label` 儲存格或文字）。

### 7.3 儲存
- 按「儲存」時執行 `validate_schema`，有錯誤就在頁面上方列出，不儲存。
- 通過驗證後寫入 SQLite，回到表單種類清單。
- 按「放棄」不寫入任何資料。

## 8. 資料儲存（SQLite）

```sql
CREATE TABLE form_types (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL UNIQUE,
    source_filename TEXT NOT NULL,
    source_format   TEXT NOT NULL,          -- docx / xlsx / pdf
    template_blob   BLOB NOT NULL,          -- 範本原檔，之後處理填好的文件時需要比對
    schema_json     TEXT NOT NULL,          -- FormSchema 的 JSON
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
```

- Document IR 不另外儲存，需要時由 `template_blob` 重新解析，避免解析邏輯更新後資料不一致。
- 審核規則等其他資料表，在後續版本新增。

## 9. LLM 預留介面總表

| 代號 | 用途 | 位置 | 本版替代方式 | 接上後的輸入與輸出 |
|---|---|---|---|---|
| LLM-H1 | 欄位英文代號命名 | `detect/llm_hooks.py` → `suggest_field_ids()` | 流水號 `f01`… | 輸入：標籤清單；輸出：代號清單 |
| LLM-H2 | 不確定欄位的型別判斷 | `detect/llm_hooks.py` → `infer_types()` | 預設 `text`，使用者修正 | 輸入：標籤與附近文字；輸出：型別、格式提示 |
| LLM-H3 | 遺漏欄位補偵測 | `detect/llm_hooks.py` → `find_missing_fields()` | 使用者手動新增 | 輸入：MarkItDown 文字＋已偵測欄位；輸出：建議新增的欄位與位置 |
| LLM-H4 | 必填建議 | `detect/llm_hooks.py` → `suggest_required()` | 預設不必填，使用者勾選 | 輸入：表單名稱＋欄位清單；輸出：建議必填的欄位 |

- 四個函式本版都存在，但直接回傳「不做任何修改」的結果，讓主流程不需要因為接上 LLM 而改動。
- 透過設定檔 `config.toml` 的 `llm.enabled = false` 控制；接上模型後改為 `true`。
- 所有 LLM 的建議都只是「草稿」，一律經由覆核介面讓使用者確認。
- 接上時的注意事項：7B 模型能力有限，每次呼叫只處理小而明確的任務，輸出以 JSON Schema 限制格式，並用 Pydantic 驗證；驗證失敗時重試或保留本版的替代結果。

## 10. 單元測試

單元測試資料放在 `tests/unit/`，由開發者以程式產生（`python-docx`、`openpyxl` 產生 Word、Excel；PDF 以程式組合線條與文字資料，模擬 Office 匯出的結構）。每份測試資料只測一個情況。

- `test_parsers.py`：
  - Word、Excel：合併儲存格的 rowspan、colspan 是否正確；區塊順序是否與原文件一致；Excel 框線空白格是否保留；底線格式與符號字型是否正確轉換。
  - PDF：細長矩形轉線條、線段合併、表格格線與合併儲存格重建、文字分配到儲存格、繪製底線與下框線轉成 BlankSpan、符號字元對照、重複表頭、掃描檔與亂碼偵測。
- `test_detect.py`：每條規則（T1～T4、I1～I5）、型別推斷、合併與去重，各有獨立的測試。
- `test_schema.py`：驗證規則、JSON 序列化與還原、SQLite 存取。

## 11. 開發順序

| 步驟 | 內容 | 產出 |
|---|---|---|
| 1 | 專案骨架、相依套件、單元測試資料 | 可執行的空專案 |
| 2 | Document IR 與 Word、Excel 解析器 | 範本可轉成 IR，通過 parser 單元測試 |
| 3 | 欄位偵測規則與型別推斷 | 通過偵測單元測試 |
| 4 | PDF 解析器（前置檢查、線條整理、表格重建、底線、符號字元） | PDF 轉成 IR，沿用同一套偵測規則，通過 PDF 單元測試 |
| 5 | Form Schema、驗證、SQLite 儲存 | 可存取表單種類 |
| 6 | Streamlit 三個頁面與範本預覽（含 PDF 頁面圖片預覽） | 可完整操作建立流程 |
| 7 | LLM 預留介面與設定檔 | 介面就位，預設關閉 |

PDF 安排在偵測規則完成之後，是因為三種格式共用同一套偵測規則，先在結構明確的 Word、Excel 上把規則做穩，PDF 只需處理解析的部分。

相依套件：`python-docx`、`openpyxl`、`lxml`、`pdfplumber`（內含 `pypdfium2`，供頁面轉圖片）、`pypdf`（讀取 AcroForm）、`pydantic`、`streamlit`、`pytest`；`markitdown` 在【LLM-H3】接上時才需要。

## 12. 待確認事項
1. 明細表：範本中是否會出現？若不會，T3 規則與 `detail_table` 型別可先不做。
2. 一種表單是否可能有多個版本的範本（例如新舊版請假單並存）？本版假設一個表單種類對應一份範本。
