# 新增標準答案（template/collected，2026-11-25）

`template/collected/` 原本收集了 406 個檔案（101form 247、mohw 39、nthu 62、smartsheet 58）。nthu 裡有 28 個 .doc／.odt 檔，和轉好的 .docx 同名重複，2026-11-26 已移出（見〈跳過的〉），現在剩 378 個。分兩批做標準答案，放在 `aieip/tests/golden/`，檔名前面加上來源（例如 `101form-請假單`）：

- **第一批 42 份**：挑有代表性的版面（101form 15、mohw 10、nthu 7、smartsheet 10）。
- **第二批 319 份**：其餘全部（101form 232、mohw 25、nthu 22、smartsheet 40）。

共做了 361 份。其中 20 份和別份重複（見〈去除重複〉），另外依你的回覆拿掉 2 份，都已移出。留下 339 份新標準答案，加上原有 12 份，共 351 份。每份的 `source` 記錄原檔位置，`description` 說明版面與處理方式。**全部是草稿，等你核對。**

## 怎麼做的

- **沒有用 Word 開啟。** 只依解析出來的文件樹（每一格的文字、合併範圍、段落）判斷版面；判斷「間隔欄」或「填寫格在右邊還是下面」時，另外讀了 Word 的欄寬與 Excel 的欄寬、列高、資料驗證。沒有對照畫面，所以位置判斷比以前的 12 份更需要核對。
- **第二批的擬稿方式**：
  - 101form 232 份：先用程式依文件樹擬稿（不用 aieip 的偵測規則；左標籤右填寫、標籤在上、冒號後留白、明細表等慣例寫成程式），程式列出疑點（未用的文字、未指派的空白格、□、底線、年月日、巢狀表格）。有疑點的 116 份逐份看文件樹修正（二維表格、期間「＿至＿」、行內留白、清單格、金額逐位分格等）；沒有疑點的 116 份直接採用。
  - mohw 25、nthu 22、smartsheet 40 份：逐份看文件樹手寫。
- **處理成測試用的檔案**（golden 目錄裡的是處理後的檔案，原檔沒動；Excel 是直接改 XML，公式與快取值、格式都保留）：
  - 第一批：smartsheet Nonprofit RFQ、Basic Purchase Order、IT Change Request、Travel Expense Report（清除範例的 0／X／XX/XX/XX；Basic Purchase Order、IT Change Request 裡已填好的 EXAMPLE 工作表已刪除）。
  - 第二批 22 份：
    - 預先勾選的 ■ 改為 □：101form 委外廠商維護人員保密切結書、mohw 藥品許可證展延申請書、藥品許可證變更登記申請書。
    - 刪除已填好的範例工作表：smartsheet Business Expense Reimbursement（EXAMPLE）、Simple Corrective Action Plan（EX）。（原本是隱藏，2026-11-26 改成整張刪除；刪除前後解析結果相同。）
    - 刪除表格裡已填好的「範例」列（ABC丸）：mohw 個人少量自用貨品進口切結書。
    - 清除範例值（0、$0.00、Description、Product 1、明細列的 MM/DD/YY、X、範例人名等）：nthu 支出憑證黏存單；smartsheet basic-rfq（Excel／Word）、basic-purchase-order（Word）、construction-PO（Excel／Word）、manufacturing-rfq（Excel／Word）、service-PO（Excel／Word）、purchase-requisition（Excel／Word）、Compensatory Time、Overtime Authorization、Overtime Request、Petty Cash、Business Expense、Simple CAP。每份清了哪些格寫在該檔的 `description`。
    - 單獨一格的示範文字（MM/DD/YY、Name、YOUR COMPANY NAME）保留，當作填寫處（慣例 10）。
  - 其他直接複製。
  - **2026-11-26 清掉廣告**：`template\` 底下的原檔和 `aieip/tests/golden/` 的測試檔都清了。處理前的檔案在 `C:\Users\Chang\AppData\Local\Temp\gold\before_drop_ads\`（第一次）、`before_drop_ads2\`（第二次，保留原本的資料夾結構）。
    - smartsheet（含 Example 檔）：連到 smartsheet.com、bit.ly、goo.gl 的廣告圖片移除；「CLICK HERE TO CREATE IN SMARTSHEET」連結格的文字和連結移除。「- Disclaimer -」工作表（免責聲明）不是廣告，所以保留。
    - 101form：頁首的「百加資通 Hundred Plus」宣傳橫幅，以及頁尾「本表單由百加資通股份有限公司提供…」「如表單需要E化與行動化…https://www.hundredplus.com」兩行。
      - **`template/collected/101form/人事薪酬/人事調任公告單.docx` 沒清到**：處理時這個檔案正被 Word 開著，寫不進去。它的測試檔已清好。
    - `request-for-information-template-04`：第 2 頁的 Levelset 廣告。Word 檔刪掉最後 3 段，`template/pdf/` 的 PDF 刪掉第 2 頁。
    - 除了 RFI-04 少了最後 3 段（裡面沒有欄位），清理前後解析出來的文件樹完全相同。
- **解析器修正（2026-11-26）**：Word 清單的項目符號如果是 □、○（含符號字型的方框），現在會讀成段落文字開頭的 □／○。原本讀不到，所以 nthu 會計事項申請表的勾選格看起來「沒有 □」（問題 4）。受影響的 5 份已重新檢查標準答案、更新 baseline：
  - `nthu-會計事項申請表`
  - `nthu-國內出差旅費報告表`
  - `mohw-貨品進口同意書申請書英文版`
  - `101form-自主健康聲明表`
  - `request-for-information-template-04`
- **baseline** 是目前規則偵測的分數（無條件捨去到小數兩位），之後改規則時不能低於它。第二批的 baseline 也已寫入。

## 去除重複

比對每兩份範本的全文與欄位樹（標籤序列），以下三種視為重複，每組只留一份。移出的 20 份（標準答案與範本）放在暫存資料夾 `C:\Users\Chang\AppData\Local\Temp\gold\removed_dups\`，要放回來直接搬回 `aieip/tests/golden/` 即可。

- **同一張表的 Word 版與 Excel 版**（smartsheet；欄位樹相似度 ≥ 0.95，差別只在 Excel 的小計／合計是公式格）：留 Excel 版。
- **標題不同、欄位樹完全相同**：留第一批做過的那份，否則留檔名較通用的那份。
- **欄位樹相似度 ≥ 0.9**（你回覆問題 13 選 B）：留欄位較多的那份；一樣多時，留問題 13 表格左欄那份。

| 移出 | 留下 | 原因 |
|---|---|---|
| `smartsheet-purchase-requisition-template-9181_word` | `smartsheet-purchase-requisition-template-9181` | Word／Excel 版 |
| `smartsheet-basic-purchase-order-form-template-9181_word` | `smartsheet-Basic-Purchase-Order` | Word／Excel 版 |
| `smartsheet-Simple-Corrective-Action-Plan-11714_WORD` | `smartsheet-Simple-Corrective-Action-Plan-11714` | Word／Excel 版 |
| `smartsheet-Corrective-Action-Form-11714_WORD` | `smartsheet-Corrective-Action-Form-11714` | Word／Excel 版 |
| `smartsheet-microsoft-word-service-purchase-order-template-9181_word` | `smartsheet-excel-service-purchase-order-template-9181` | Word／Excel 版 |
| `smartsheet-construction-purchase-order-template-9181_word` | `smartsheet-construction-purchase-order-template-9181` | Word／Excel 版 |
| `smartsheet-Printable-Business-Expense`（第一批） | `smartsheet-Business-Expense-Reimbursement-Form-8739` | Word／Excel 版 |
| `smartsheet-Inventory-Release-Form-11311`、`smartsheet-Inventory-Release-Form-11311_WORD`、`smartsheet-Inventory-Request-Form-11311_WORD`、`smartsheet-Inventory-Transfer-Form-11311`、`smartsheet-Inventory-Transfer-Form-11311_WORD` | `smartsheet-Inventory-Request-Form-11311` | 三張只差標題（RELEASE／REQUEST／TRANSFER FORM），各有 Word／Excel 版 |
| `mohw-衛福部空白廣告核定表` | `mohw-表三中藥藥品廣告申請核定表` | 只差標題 |
| `mohw-新藥商對移轉藥品無相同處方之切結書` | `mohw-新藥商對藥物切結書` | 只差標題與內文一句 |
| `101form-風險評鑑工作表` | `101form-殘餘風險評鑑工作表`（第一批） | 只差標題 |
| `101form-文件原始檔調閱申請單01` | `101form-文件PDF調閱申請單01` | 只差標題 |
| `mohw-專案申請切結` | `mohw-切結書-提取物` | 相似度 0.96；後者多一個欄位 |
| `101form-員工請款單` | `101form-公司營運費用請款單` | 相似度 0.94；只有一個欄位不同 |
| `mohw-表一中藥藥品廣告申請書` | `mohw-表二中藥藥品廣告展延申請書` | 相似度 0.93；後者多一個欄位 |
| `101form-部門年度計畫表單` | `101form-個人年度計畫表單` | 相似度 0.91；只有一個欄位名稱不同 |

**依你的回覆拿掉的**：放在 `C:\Users\Chang\AppData\Local\Temp\gold\removed_by_review\`。
- `mohw-進口未變性酒精申請書`（問題 6：刪除，不納入）。
- `smartsheet-Inventory-Disposal-Form-11311`（問題 9 選 C：檔名是庫存報廢，內容是危害登記表）。

**相似但沒有去掉的**：相似度 0.80～0.9 的 5 組，見下面問題 13。

## 新增的慣例（要請你確認）

以前的 12 份沒有遇到、這次第一次定下來的寫法。各份用到的已寫進該檔的 `conventions`。**請回覆不同意的編號與你要的寫法；沒提到的我就當作同意。**

1. **必填記號「*」不寫進標籤**，另外記 `required: true`（101form 每一份都有）。目前規則偵測會把「*」留在標籤裡，所以這些欄位的標籤比對都算錯。
2. **表頭下只有一列空白時，每欄是一個欄位**（上層是區塊標題）；兩列以上空白才是明細表。這沿用 label_relations 第 2、15 條，但像銷貨單的品項表只有一列，記成一個個欄位，不是明細表。
3. **標籤去除項目編號**（1.、一、、①、A.、壹），沿用原有標準答案的做法。「※」（申請人勿填）也不寫進標籤。
4. **行內底線沒有專用標籤時**，標籤取前方的文字（「中華民國　年　月　日」→「中華民國」、「致＿＿」→「致」）；前方沒有可用的文字時取後方的文字（「＿＿字第＿＿號」→「字」「號」、「＿＿公司」→「公司」）。
5. **標籤後的括號說明**：短的照原文保留（「（臨床試驗必填）」），超過 15 字的填寫說明不寫進標籤（「處置方式（請依案件發生前後時序填寫…）」→「處置方式」）。
6. **選項附帶的填寫處**：沒有自己的標籤時，標籤為選項本身（沿用原有標準答案）；有自己的標籤時用自己的標籤；同一選項有多個填寫處時，以選項為群組。沒有文字的「□＿＿」自填選項，記為該題底下的填寫處。
7. **「蓋章」「【蓋章】」是同一欄位的用印處**，不另列欄位。
8. **轉置的明細表**（每一欄是一筆、列標籤在左，例如國內出差旅費報告表）也記為明細表；**並排的兩組相同表頭**記為兩個明細表。
9. **Excel 公式格（小計、合計）也是欄位**；**資料驗證的下拉清單是選擇題**。
10. **示範文字**：獨立成格時是填寫處，標籤為所屬的標籤或段落標題。**句中的發單公司示範文字不算欄位**（你回覆問題 11 選 B），例如「Please make check payable to YOUR COMPANY NAME.」「[Name of Issuing Company] kindly requests…」、頁尾「please contact Name, (XXX) XXX-XXXX, Email Address」，因為這些是發單公司事先改好的固定文字。明細表列中的範例值當作要清除的填寫值。
11. **二維表格**：列標籤是群組、欄標題是欄位；列標題有好幾格時，前面的格是上層群組（101form 考核表、檢查表；nthu 印領清冊）。
12. **「＿至＿」期間是起、迄兩個欄位**，標籤都用該列的標籤。
13. **標籤下方幾個沒有標題的空白格（清單）合成一個欄位**，at 列出所有空白格；**金額以萬仟佰拾元或逐位分格填寫時**，整串是一個欄位。
14. **標籤分成多段（含直排每字一段）時合併為一個標籤**；中英對照分成兩段時標籤取第一段。
15. **選項沒有題目文字時**，以選項原文組成標籤（例如「廣告新申請案/廣告展延案」）；沒有標籤的日期記為「日期」。
16. **同一張表重複時**，以「第一份」「第二份」為上層群組區分（不是範本原文；nthu 提撥管理費）。
17. **黏貼實物或影本的空白框**不是填寫欄位（mohw 黏貼表）。
18. **勾選格與選項文字分在不同格時**，at 為各選項的勾選格（smartsheet Bug Report 類的勾選格在選項右邊的窄欄）。

## 要請你回答的問題

15 題都已回覆。

### 已回覆

| 題 | 檔案（`aieip/tests/golden/`） | 你的回覆 | 處理 |
|---|---|---|---|
| 1 | `smartsheet-Bug-Report-Form`、`smartsheet-Software-Bug-Report-Form-Template-10591` | A | 維持：填寫格在標籤下一列的寬格 |
| 2 | `smartsheet-Change-Request-Form`、`smartsheet-Inventory-Requisition-Form` | A | 維持：空白窄欄是間隔 |
| 3 | `101form-薪資明細表` | A | 維持：每列兩個空白格是同一欄位 |
| 4 | `nthu-會計事項申請表` | 說明見下 | 已改 |
| 5 | `nthu-個人領據酬勞用` | A | 維持：選擇題標籤用該列的標籤 |
| 6 | `mohw-進口未變性酒精申請書` | 刪除 | 已移出，不納入 |
| 7 | `mohw-個人少量自用貨品進口切結書` | 範例要剔除 | 已刪掉「範例」列 |
| 8 | `101form-客戶抱怨處理單` | A | 維持：「部門主管」是文字 |
| 9 | `smartsheet-Inventory-Disposal-Form-11311` | C | 已移出 |
| 10 | `smartsheet-Petty-Cash-Expense-Report-8739` | B | 已改：現金盤點表記成明細表（數量、小計兩欄；印好的面額是列標題） |
| 11 | `smartsheet-Basic-Purchase-Order`、`smartsheet-Nonprofit-RFQ`、`smartsheet-basic-rfq-template-12139`、`smartsheet-construction-purchase-order-template-9181`、`smartsheet-excel-service-purchase-order-template-9181` | B | 已改：句中的發單公司示範文字共 14 個欄位拿掉 |
| 12 | 101form 程式擬稿、沒逐份看過的 115 份 | C | 維持現狀 |
| 13 | 相似的 9 組 | B | 已移出相似度 ≥ 0.9 的 4 組（見〈去除重複〉） |
| 14 | Word／Excel 同一張表 | A | 維持：只留 Excel 版 |
| 15 | `101form-在職證明書` | A | 維持：下方公司資料是印好的，不算欄位 |

**問題 4 的處理**：你說明「國內因公務搭乘計程車」下面有 2 項說明，「國外旅費」下面的選項用 ○ 當勾選格。我回頭查原檔，發現解析器漏讀了勾選格。
- 「國內因公務搭乘計程車」和國外旅費底下的 4 項，前面其實都有 □。這些 □ 是 Word 清單的項目符號，解析器原本讀不到，所以文件樹裡看不到。
  - 4 項是：搭乘外籍航空、行政費、乘座次高等級座位、乘座最高等級座位。
- 修正解析器後，標準答案改成以下這樣：
  - 「申請項目（可複選）」共 7 個 □ 選項：逾一萬元先行墊付、國內因公務搭乘計程車、國外旅費底下那 4 項、暫借款。
  - 「國外旅費：」本身沒有勾選格，當作那 4 項的標題。
  - 「國內因公務搭乘計程車」下面的 1.、2. 是說明文字，不是欄位。
  - ○ 是各項底下的子選項，例如「搭乘外籍航空」下的 5 個理由（含「其他＿＿」）、「行政費」下的 6 種費用。

## 跳過的

- 讀不了：沒有（.docx／.xlsx 都能解析）。
- 不做標準答案（清單在暫存資料夾的 `skipped.txt`）：
  - 已填好的範例檔，不做標準答案、也不列入統計（共 10 個，都在 `template/collected/` 底下；原檔沒刪）：
    - `smartsheet/IC-Basic-Change-Request-Form-Example_WORD.docx`（空白版：`IC-Basic-Change-Request-Form_WORD.docx`）
    - `smartsheet/IC-Change-Request-Form-Example_WORD.docx`（空白版：`IC-Change-Request-Form-Template_WORD.docx`）
    - `smartsheet/IC-IT-Change-Request-Form-Example-Template.xlsx`（空白版：`IC-IT-Change-Request-Form-Template.xlsx`）
    - `smartsheet/IC-Simple-Corrective-Action-Plan-Template-with-Sample-Data-11714.xlsx`、`…_WORD.docx`（空白版：`IC-Simple-Corrective-Action-Plan-11714.xlsx`）
    - `smartsheet/ic-basic-purchase-order-form-template-example-9181.xlsx`、`…_word.docx`（空白版：`ic-basic-purchase-order-form-template-9181.xlsx`）
    - `smartsheet/ic-microsoft-word-nonprofit-rfq-template-example_word-12139.docx`（空白版：`ic-microsoft-word-nonprofit-rfq-template_word-12139.docx`）
    - `mohw/藥品動態廣告範例_0001071001.docx`、`mohw/藥品平面廣告範例_0001070001.docx`
  - nthu 的 .doc 11 個、.odt 17 個：都已有同名的 .docx，標準答案用 .docx。這 28 個原檔已從 `template/collected/nthu/` 移到 `C:\Users\Chang\AppData\Local\Temp\gold\removed_originals\nthu\`。
  - nthu 的 .xls 4 個、.ods 1 個：解析器不支援，也沒有轉檔。
  - mohw：藥品動態／平面廣告範例（已填範例）、中藥材提取物…清單（不是表單）、輸入中藥材複驗申請書（內容全在文字方塊）。

## 其他

- `aieip/tests/test_experiment.py` 的題目數量與塗色測試改為只用原本 12 份（題目數量對應 docs/experiments 的紀錄）。`python -m aieip.tools.experiment` 等實驗工具預設會用全部 351 份。
- 發現 `aieip/tools/field_marks.py` 的問題：在 mohw 授權輸出入藥物報備申請書上塗色後，「(聯絡人:　　　,」中的空白會被解析成底線。原因是塗色時把有底線格式的 run 切開，切出只有空白的 run，解析器就把它轉成「_」。還沒修。

## 各份分數（只用規則、啟用的欄位）

339 份逐份的欄位數、precision、recall 與擬答案方式在 `docs/golden_collected_scores.csv`。依來源合計：

| 來源 | 份數 | 欄位數 | precision | recall |
|---|---|---|---|---|
| 101form | 243 | 3,275 | 99% | 86% |
| mohw | 30 | 674 | 78% | 63% |
| nthu | 29 | 539 | 76% | 63% |
| smartsheet | 37 | 835 | 67% | 68% |
| **合計** | 339 | 5,323 | 89% | 78% |

（原本 12 份是 99.7%、88.8%。101form 分數高，一部分是因為一半的答案由擬稿程式產生，擬稿程式和偵測規則認得的版面相近。）

recall 最低的幾份：`smartsheet-Bug-Report-Form`（13%）；`mohw-新藥商對藥物切結書`、`mohw-切結書-提取物`、`mohw-切結書丙`（13～20%，切結書內文的行內留白）；`101form-供應委外廠商評鑑表`（24%，二維評分表）。

第一批 42 份的明細：

| 標準答案 | 原檔 | 欄位數 | precision | recall |
|---|---|---|---|---|
| `101form-任用聘請書` | `101form/人事薪酬/任用聘請書.docx` | 9 | 100% | 44% |
| `101form-保密切結與員工資安守則` | `101form/人事薪酬/保密切結與員工資安守則.docx` | 8 | 100% | 100% |
| `101form-合約異動申請單` | `101form/總務行政/合約異動申請單.docx` | 13 | 100% | 100% |
| `101form-員工考核表02` | `101form/人事薪酬/員工考核表02.docx` | 50 | 100% | 34% |
| `101form-客戶抱怨處理單` | `101form/行銷業務/客戶抱怨處理單.docx` | 36 | 100% | 97% |
| `101form-客戶滿意度調查表` | `101form/行銷業務/客戶滿意度調查表.docx` | 25 | 100% | 92% |
| `101form-新進員工基本資料` | `101form/人事薪酬/新進員工基本資料.docx` | 52 | 100% | 96% |
| `101form-殘餘風險評鑑工作表` | `101form/資訊管理/殘餘風險評鑑工作表.docx` | 15 | 100% | 87% |
| `101form-派車單` | `101form/總務行政/派車單.docx` | 37 | 100% | 97% |
| `101form-自主健康聲明表` | `101form/總務行政/自主健康聲明表(內部用).docx` | 15 | 71% | 80% |
| `101form-薪資明細表` | `101form/人事薪酬/薪資明細表.docx` | 24 | 100% | 96% |
| `101form-請假單` | `101form/人事薪酬/請假單.docx` | 11 | 100% | 91% |
| `101form-資訊安全及個資事件報告單` | `101form/資訊管理/資訊安全及個資事件報告單.docx` | 15 | 70% | 93% |
| `101form-銷貨單` | `101form/行銷業務/銷貨單.docx` | 38 | 100% | 97% |
| `101form-領據` | `101form/財務管理/領據.docx` | 13 | 92% | 85% |
| `mohw-中藥不良反應通報表` | `mohw/中藥不良反應通報表-20240222.docx` | 62 | 96% | 73% |
| `mohw-中藥藥品廣告簡化展延申請查檢表` | `mohw/表五、中藥藥品廣告簡化展延申請查檢表_0000651008.docx` | 51 | 100% | 53% |
| `mohw-個人少量自用貨品進口切結書` | `mohw/個人少量自用貨品進口切結書.docx` | 8 | 33% | 75% |
| `mohw-切結書丁` | `mohw/切結書丁_0000885000.docx` | 5 | 100% | 40% |
| `mohw-授權輸出入藥物報備申請書` | `mohw/授權輸出入藥物報備申請書1060214_00435970000000.docx` | 16 | 48% | 100% |
| `mohw-藥品委託檢驗申請表` | `mohw/藥品委託檢驗申請表.docx` | 8 | 67% | 100% |
| `mohw-藥品查驗登記申請書` | `mohw/藥品查驗登記申請書.docx` | 37 | 100% | 57% |
| `mohw-退費申請書` | `mohw/退費申請書_0033176000.docx` | 14 | 100% | 50% |
| `mohw-進出口中藥商統編簽審號碼申請` | `mohw/進出口中藥商統編簽審號碼申請_0043596001.docx` | 14 | 89% | 57% |
| `mohw-進口未變性酒精申請書`（已移出，問題 6） | `mohw/1031223進口未變性酒精申請書(中藥藥酒).docx` | 65 | 74% | 43% |
| `nthu-個人領據酬勞用` | `nthu/個人領據(酬勞用).docx` | 28 | 80% | 86% |
| `nthu-國內出差旅費報告表` | `nthu/國內出差旅費報告表.docx` | 32 | 54% | 44% |
| `nthu-會計事項申請表` | `nthu/會計事項申請表.docx` | 30 | 90% | 90% |
| `nthu-校內轉帳` | `nthu/校內轉帳.docx` | 17 | 78% | 82% |
| `nthu-粘存單支出收回` | `nthu/粘存單-支出收回.docx` | 27 | 67% | 59% |
| `nthu-論文口試審查費印領清冊` | `nthu/論文口試審查費印領清冊.docx` | 9 | 38% | 33% |
| `nthu-變更會計事項申請表資本門` | `nthu/變更會計事項申請表-資本門.docx` | 16 | 65% | 94% |
| `smartsheet-Basic-Purchase-Order` | `smartsheet/ic-basic-purchase-order-form-template-9181.xlsx` | 35 | 48% | 57% |
| `smartsheet-Bug-Report-Form` | `smartsheet/IC-Bug-Report-Form-Template-10591.xlsx` | 16 | 9% | 12% |
| `smartsheet-Change-Request-Form` | `smartsheet/IC-Change-Request-Form-Template_WORD.docx` | 26 | 65% | 77% |
| `smartsheet-Contract-Change-Order` | `smartsheet/IC-Contract-Change-Order-Template-8874-Updated.docx` | 40 | 100% | 98% |
| `smartsheet-Employee-Leave-Request` | `smartsheet/IC-Employee-Leave-Request-Form-10678.xlsx` | 20 | 88% | 70% |
| `smartsheet-Inventory-Requisition-Form` | `smartsheet/IC-Inventory-Requisition-Form-11311_WORD.docx` | 29 | 73% | 83% |
| `smartsheet-IT-Change-Request` | `smartsheet/IC-IT-Change-Request-Form-Template.xlsx` | 32 | 74% | 100% |
| `smartsheet-Nonprofit-RFQ` | `smartsheet/ic-microsoft-word-nonprofit-rfq-template_word-12139.docx` | 34 | 100% | 68% |
| `smartsheet-Printable-Business-Expense`（已移出，重複） | `smartsheet/IC-Printable-Business-Expense-8739_WORD.docx` | 15 | 93% | 93% |
| `smartsheet-Travel-Expense-Report` | `smartsheet/IC-Travel-Expense-Report-Template-8739.xlsx` | 39 | 53% | 49% |

第一批還在的 40 份合計 1,006 個欄位，precision 80%、recall 75%（原本 12 份是 99.7%、88.8%）。

## 擬答案用的工具

放在暫存資料夾 `C:\Users\Chang\AppData\Local\Temp\gold\`（可能被系統清掉）：`dump.py`（列出文件樹）、`draft.py`（依文件樹擬稿並列出疑點）、`fixlib.py`（修稿用：二維表格、替換行）、`build.py`（精簡格式 → expected.json；`specs/` 是第一批、`specs2/` 是第二批的精簡格式原稿）、`check.py`／`check_at.py`（檢查位置）、`baseline.py`（寫入 baseline）、`blank_xlsx.py`（Excel 隱藏工作表、清除範例值）、`blank_docx.py`（■ 改 □）、`blank_docx_cells.py`（清除 Word 表格中的範例值）、`blank_rfq.py`。要繼續用時可以搬進 `aieip/tools/`。
