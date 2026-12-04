# AIEIP — 表單範本建立階段 MVP（v0.6）

依 `plan.md` 實作：上傳空白範本（Word / Excel / PDF）→ 解析成 Document IR → 啟發式偵測欄位 → AI 判斷（本機 Ollama，必要） → 覆核介面修正 → 存入 SQLite。

## 安裝與執行

```bash
uv venv .venv
.venv\Scripts\activate            # macOS / Linux：source .venv/bin/activate
uv pip install -e .[dev]

streamlit run aieip/app/streamlit_app.py     # 開啟介面（需本機 Ollama 與 qwen3.5:4b，連不上時上傳會報錯；Word 範本的附圖需要本機 Word，沒有時只給文字）
                                             # 換一個資料庫：先設環境變數 AIEIP_DB_PATH
pytest                                       # 單元測試
python -m aieip.tests.unit.generate          # 重新產生單元測試資料（測試時也會自動產生）
python -m aieip.tools.evaluate -v            # 以標準答案評估欄位偵測（只用規則，作為基準）
python -m aieip.tools.evaluate --llm         # 同時評估「規則＋LLM」（需本機 Ollama 與 qwen3.5:4b）
python -m aieip.tools.experiment            # AI 判斷的實驗：每類問題 × 3 種問法 × 2 個模型（需本機 Ollama，約 10 分鐘）
pytest -m llm                                # LLM 整合測試（需本機 Ollama；一般 pytest 預設略過）

# 審核階段（docs/audit.md）
python -m aieip.tools.check_rules            # 檢查審核規則檔（--form 表單名稱：對照資料庫裡覆核完成的欄位）
python -m aieip.tools.audit_one NTDZ193      # 審核一份合成表單（--no-llm 只跑程式規則）
```

資料庫預設在 `data/aieip.db`（`aieip/config.toml` 的 `store.db_path`）。所有閾值集中在 `aieip/config.toml`。

## 模組

| 路徑 | 內容 |
|---|---|
| `aieip/core/ir.py` | Document IR（Table / Cell / Paragraph / BlankSpan / Document） |
| `aieip/core/parsers/` | `parse(path)` 依副檔名分派；`docx_parser`、`xlsx_parser`、`pdf_parser`、`pdf_geometry`（線條整理、表格重建）、`pdf_symbols`（Wingdings 對照表） |
| `aieip/core/text_utils.py` | 冒號統一、`is_blank`、標籤整理 |
| `aieip/core/detect/` | `detect_fields(doc)`：`classify`（儲存格分類）、`table_rules`（T1～T10、重複標籤加上層標題）、`inline_rules`（I1～I6）、`type_infer`、`regions`（區塊切分，供 LLM 以區塊為單位判斷）、`llm_hooks`（AI 判斷的進入點：勾選矩陣、規則不確定的欄位、能不能複選、已寫進程式，型別不問；必填建議、找漏掉的欄位尚未實作）、合併與去重 |
| `aieip/core/llm/` | LLM 輔助判斷（連不上模型時報錯 `LLMUnavailableError`）：`client`（`OllamaClient`、測試用 `FakeClient`，可附圖）、`context`（位置說明、同一欄往上的標題、標籤那一列、Word 表格的對角斜線）、`images`（位置附近的放大圖；Word 範本用本機 Word 匯出 PDF）、`prompts`（第 3 版提示詞：規則不確定的欄位問區塊、能不能複選先說明選項關係，都先寫理由再回答；勾選矩陣沿用第 2 版的 yes／no；`PROMPT_VERSION`）、`review`（H2：勾選矩陣合併、低信心候選問區塊、能不能複選） |
| `aieip/core/locations.py` | `format_location`：位置顯示文字（覆核介面與標準答案共用） |
| `aieip/core/models.py` | `FieldCandidate`、`Location`、`Anchor` |
| `aieip/core/schema.py` | `Field`、`FormSchema`、`build_schema`、`validate_schema` |
| `aieip/core/audit/` | 審核階段（移植自 form-review，見 `docs/audit.md`）：`audit_form(form, ruleset, client)`；`models`（欄位值、規則、審核結果；`template_from_schema` 把 FormSchema 轉成欄位定義檔）、`program`（程式規則）、`ai`（AI 是／否＋引用原文）、`facts`（AI 抽事實＋程式查表比對）、`validate`（規則檔檢查）、`numbers`（帶單位的金額） |
| `aieip/core/store.py` | SQLite 存取：`save_form_type / load_form_type / list_form_types / delete_form_type` |
| `aieip/tools/evaluate.py` | 以標準答案評估偵測結果：precision／recall、標籤、型別、選項／複選／子欄位正確率；`--llm` 另列「規則＋LLM」與 LLM 改對／改錯／多抓 |
| `aieip/core/extract.py` | 從填好的文件取值：`extract_values(schema, 範本, 填好的文件)` → 審核用的 `FilledForm`。拿範本和填好的文件逐段比對，多出來的字就是填的值（見 `docs/audit.md`） |
| `aieip/core/audit/draft.py` | AI 起草審核規則：一句話 → 規則草稿（欄位只能從表單欄位中選），使用者在規則頁核對後儲存 |
| `aieip/tools/check_rules.py`、`audit_one.py` | 審核：檢查規則檔、審核一份表單（示範規則與資料在 `aieip/tests/audit_demo/`，只供單元測試） |
| `aieip/tools/experiment.py` | AI 判斷的實驗：由標準答案產生題目，每類問題比較 3 種問法 × 2 個模型，輸出題目、請求、回答與計分表（用第 2 版提示詞 `legacy_prompts.py`） |
| `aieip/app/` | Streamlit（頁面放在 `views/`，避開 Streamlit 對 `pages/` 資料夾的自動載入）：範本建立（表單種類清單、上傳與命名、欄位覆核）、審核（審核規則、文件審核）；`audit_ui.py`（規則編輯器與核對表格的轉換）；`preview.py`（Word/Excel 以 HTML 重繪、PDF 頁面圖片＋標示框） |
| `aieip/tests/` | `test_parsers.py`、`test_detect.py`、`test_detect_ext.py`、`test_schema.py`、`test_llm.py`、`test_audit.py`、`test_audit_ui.py`、`test_extract.py`（以 FakeClient 測試，不需 GPU；取值在真實範本上用 python-docx 填值再取回來）；`audit_demo/`：審核的示範規則、合成表單與合成資料庫；`unit/generate.py` 以程式產生測試資料；`golden/`：真實範本與標準答案（`<名稱>.expected.json`），只用規則的結果不得低於檔內 `baseline` |
| `docs/audit.md` | 審核階段的設計、和建立階段的銜接、和 form-review 的差異 |
| `docs/llm_design.md` | LLM 輔助判斷的設計（各類問題、呼叫方式、實驗計畫、評估、實作順序） |
| `docs/experiments/<日期>/` | 每次實驗的原始數據（`questions.json`、`requests.json`、`answers.json`）、計分表 `results.md` 與實驗報告 `report.md` |

## 與規格的差異與補充

- **PDF 表格重建**：未呼叫 pdfplumber `find_tables`，改以自行整理的線段做「相交分群 → 格線 → 依邊線判斷合併」（規格 4.4.3 第 2～5 步），因為合併儲存格判斷本來就需要這些線段；結果涵蓋 `find_tables` 的情況，另可處理 1×1 外框與不規則外形。
- **儲存格分類**多一類 `static`（純數字，例如明細表項次 1、2、3），讓 T3 能接受「項次」欄。
- **I1 延伸**：PDF 繪製底線（BlankSpan）左側若是沒有冒號的標籤（Excel 常見的「申請人」＋下框線），也產生 I1 欄位。
- **I4**：「年 月 日」之間至少要有填寫空間，避免把「出生年月日」標籤誤判為日期；兩個日期以「至」相連時標籤加上（起）（迄）。
- **型別推斷**：除規格關鍵字外，常見文字標籤（姓名、地址、部門…）視為確定的 `text`，不標示「型別不確定」。
- **資料模型補充欄位**：`Cell.nested`、`Table.repeated_header`、`Paragraph.char_x`（計算行內欄位 bbox）、`Document.page_sizes`（驗證手動框選範圍）、`Field.note`／`blank_rows`（備註與明細表空白列數，重新開啟時一致）。`Location.block` 允許 `None`，供 PDF 手動框選的頁面區域使用。
- **通用規則擴充**（規則只負責「找位置」，語意判斷留給 LLM，見 `docs/llm_design.md`）：
  - **標籤整理**：去除開頭項目編號（`(A)`、`一、`、`1.`）與結尾問號；成對括號保留（`BOM(助理)`）。
  - **多行選項延續**：同一儲存格中以勾選符號開頭、接在一組選項之後的段落，與前一段合併為同一題（I2）。
  - **I5 擴充**：任何選項附帶的填寫區都產生欄位，例如「□其他：____」→「其他」；組樹時掛在所屬的選擇題底下。
  - **複選**：選項附近有「可複選／多選」時設為複選；選項分布在 ≥ 3 行時加註「請確認是否可複選」。
  - **I1**：冒號後只接空白直到行尾也算；長文字格中含「標籤：＋空白」時整格交給行內規則（例如「軟體變更：　　零件變更：」）。
  - **I6 冒號結尾的提示句**：段落以冒號結尾（可接說明括號）→ 填寫區在其後，例如「一、申請事由：(請詳述)」「填寫日期*：」。後面是空段或位於大型合併格 → 高信心，否則低信心。
  - **T5 二維表格**：一列欄標題＋ ≥ 2 列資料，每欄一律是標籤或一律空白 → 每個空白格一個欄位，標籤「列標籤－欄標題」，型別依欄標題推斷。
    欄標題是否為同一題的選項，由 AI 判斷。
  - **T9 分組列**：左側群組名跨多列、右側每列一個子標籤，且 ≥ 2 組的子標籤依序相同（核准區塊的 Signature／Date／Printed Name）→ 子欄位加上上層「群組名」（保留整句）；群組最左側跨整組的空白格為勾選框，勾選框就是群組節點（標籤為群組名），子欄位掛在它底下。
  - **T10 列標題＋格內小標題（低信心）**：「Purchase Cost｜QTY｜Amount｜Frequency of Request｜…」這類列中，小標題格本身是填寫位置 → 「Purchase Cost」底下的「QTY」。同一列之後要再有一組「標籤＋填寫位置」（排除代碼圖例列），是否啟用由 AI 判斷。
  - **欄標題優先**：右側空白格上方另有欄標題、且左側標籤本身也是欄標題時，不使用 T1（會簽欄「技管｜主管」）。
  - **標籤長度（中英文共用上限）**：中文每字算 1；含英數字的詞算 1 + 字元數 // 5（`Date` = 1、`Purchase` = 2）；只有符號的片段每字元算 1。英文標籤不再因字元數多而被當成說明文字。
  - **勾選框的其他寫法**：判斷時把「[   ]」與 U+206D 視為「□」（長度不變，位置仍對應原文；IR 不改）。選項文字可含單一空白（`□Other External`），但不含括號開頭的說明。
  - **T6 標籤上方空白格**：標籤格正上方是同寬空白格、且下方不是空白格 → 上方為填寫區（簽名空間在上、標籤在下）。標籤像簽核欄（簽名、核准、日期…）時高信心，否則低信心。
  - **I7 底線在上、標籤在下**：整段只有底線／虛線、下一段是標籤（多欄依 tab 配對）；或段首底線後接標籤（`____ Pastor’s Signature`）。
  - **I1 無冒號**：未被其他規則涵蓋的底線（≥ 3），標籤取前方以 tab／大段空白分隔的最後一段（`Requested By____`）；該段含冒號時取冒號前，冒號前為空時取再前一段（冒號後是預填格式）。
  - **T7 預留文字（低信心）**：冒號結尾的標題下 ≥ 2 段短文字、或標籤格右側 ≥ 2 段短文字 → 每段一個欄位（標籤為該段文字、上層為標題）；「日期： 日期」這類重複寫法 → 冒號後為預留位置。
  - **T4 讓位**：「標籤：」格正下方是同欄空白格或行內樣式格、或右側是行內樣式格時不套用 T4（填寫區在下方／右側）。
  - **明細表**：一半以上欄標題以冒號結尾時不視為明細表（是一般標籤）；多列表頭的子標題展開為子欄位，上層標題是明細表底下的群組。
  - **T8 勾選格在選項左側**：題目格右側每列都是「空白格＋選項文字」成對、且以選項文字或下一個題目結束 → 一題選擇題（「Change Type｜□｜Application｜□｜Database」）。
  - **斜線分隔的選項**：「Faculty / Library / Admin /」「Yes / No」「Accept / Reject」→ 選擇題；最後一項為填寫區時另產生選擇題底下的「其他」說明欄位。為避免誤判「Requestor’s Signature / Date」，每項 ≤ 3，且須為常見對立詞，或斜線前後有空白並以斜線結尾／最後一項為填寫區／≥ 3 項。
  - **已填值的固定資訊**：單段「標籤: 內容」且冒號後有實際內容（非括號說明）→ 說明文字（「Email: purchasing@…」）。
  - **預填格式與底線說明**：底線前以「/」「-」結尾的片段（`UM.C/625/1/HIR/ ____`）是預填格式，標籤往前找；「____(name)____」的括號說明屬於前一條底線。
  - **英文標籤與型別**：取標籤時保留英文詞間的單一空白（「Check one」不再截成「one」）；型別推斷加入英文關鍵字（標籤以日期或數量開頭時是日期或數字，其餘含簽核詞的標籤優先於日期，型別是文字；單獨的「Number」是編號、「Number of …」才是數量）。
  - **提示句右側空白**：說明文字格中的提示句右側是空白格時，填寫區在右側。
  - **列高（Word）**：解析器記錄每列高度（`Table.row_heights`）。儲存格高度 ≥ 單行列高 × 文字行數 × 2 → 文字下方留有填寫空間：冒號結尾的提示句改為高信心；獨占整列、無冒號的短標籤（「Reason for the change」）也成為欄位。
  - **字級（Word）**：解析器記錄儲存格的最大字級（`Cell.font_size`，只看 run 本身的設定）。字級 ≥ 表格中位數 × 1.4 且無冒號 → 標題（「FOR INFORMATION」）。
  - **段落標題與預填內容**：有項目編號、無冒號、寬度過半張表 → 段落標題，不套用 T1；「標籤：」右側沒有自己的填寫區、下方是同寬的無冒號文字 → 下方是預填內容（不當標籤），該標籤降為低信心。
  - **行尾標籤**：同一段已有填寫區時，行尾的「標籤：」也是欄位（「Assigned to:　　　Date:」）。
  - **不支援**：文字方塊與繪圖物件（方框、線條）內的內容不解析；內容控制項的文字照一般文字處理。
  - **重複標籤加上層標題**：同表格內同名時加一層上層節點（群組）。上層標題依序找：標籤格正上方涵蓋它的較寬標題格（「電子製程」底下的「生管」）→ 往上最近的整列區塊標題（「Change Implementation」底下的「Date」）；本身是欄位的格子不算標題。同名欄位的上層標題全部相同時不加，就是同名的節點，由欄位樹上的位置區分（不加編號）。
    型別以欄位本身的標籤推斷，判斷不出來時才連同上層一起看（「…approval…」底下的「Date」是日期）。
  - **型別推斷**：以「日」結尾的名詞（收受日、到職日）為日期。
  - **信心**：`FieldCandidate.confidence`／`Field.confidence`（high／low）。新上傳時低信心欄位預設不啟用（`Field.enabled`）並加註；儲存時只留啟用的節點，從資料庫開啟時一律啟用。
  - **區塊**：`Field.region`。表格依分節列切開（項目編號開頭、或橫跨 ≥ 1/3 寬度的文字格），每塊 ≤ 60 格。
- **依來源分布調整規則**（2026-11-26，`docs/experiments/2026-11-26-rule-tuning/report.md`）：351 份標準答案依 `template/collected/` 的資料夾分來源評估（101form、mohw、nthu、smartsheet Word／Excel、templatelab、office；驗證 ECN 另列，不用來調整），以「各來源平均」為準（101form 占欄位 58%，不讓它主導）。只用規則、只算啟用的 F1：各來源平均 0.761 → 0.801。
  - **Excel 框線**：解析器記錄每格的欄寬與框線（`Cell.width`、`Cell.borders`）。框線圍成一框、但沒有合併的相鄰格解析成一個合併格；工作表有用框線時，完全沒有框線的空白格不是填寫格（留白欄、間隔欄）。
  - **I6 短提示句**：標籤 ≤ 8 字、是格內最後一段，或下一段也是「標籤：」（不是「B.」這類選項列）→ 高信心（101form 的「填寫日期*：」）。
  - **一段一個選項的清單**：同一格中一段只有一個選項、下一段也以勾選符號開頭，且有題目（前面的題目段落、左側標籤或題目格、上方欄標題）→ 併成一題；沒有題目的各自獨立。
  - **T5 二維表格**：列標籤欄可以是長句（填寫欄須在標籤欄右側），欄標題底下可以是「跨列的群組格＋這一列的標籤格」。
  - **停用的規則**（`aieip/config.toml` 的 `detect.disabled_rules`）：沒有任何一個來源中對到欄位的範本 ≥ 2 份且 ≥ 20% 的 T6、T8、T9、T10。整條不執行，程式碼保留，從設定拿掉即恢復；代價都在 templatelab（少對到 9 個、多抓 5 個）。
- **文件樹與欄位樹**（2026-11-25）：解析結果是文件樹（文件 →（工作表／頁）→ 表格 → 列 → 儲存格 →（段落｜巢狀表格）），位置是路徑（`T1/R2/C3/P2`）；欄位是欄位樹（群組 → 欄位），整棵存成一個 JSON（`schema_version` 2，舊版不轉換，請重新上傳）。欄位不另外命名，標籤就是範本上的原文；流水號 `f01`… 是後台編號，審核規則用它指欄位，畫面顯示路徑文字（「收件者／公司名稱」）。覆核頁左邊是欄位樹、右邊編輯選取的節點。
- 單元測試的 PDF 以 reportlab 產生，需要系統中的中文 TrueType 字型（Windows 的標楷體／微軟正黑體等）；找不到時這些測試會略過。

