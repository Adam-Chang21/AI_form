# 審核階段（aieip/core/audit）

移植自 form-review（`jordan9412/form-review`，commit `cdef95f`，2026-11-11）。
這個模組負責「規則建好之後」的審核：依規則逐條檢查一份填好的表單，系統先審，人員確認。
AI 在本機執行（Ollama，`qwen3.5:4b`），公司資料不外流。

建立階段（範本 → 欄位 → 覆核）見 `plan.md`。

## 介面（2026-11-20）

| 頁面 | 做什麼 |
|---|---|
| 審核規則 | 每個表單種類一份規則（存在 SQLite 的 `audit_rulesets`，儲存時間就是規則版本）。用一句話描述規則 →「AI 起草」→ 在編輯器核對後儲存；也可以手動建立。可匯入／匯出 JSON 規則檔（格式同 form-review）。欄位改名後對不上的規則會列出來 |
| 文件審核 | 上傳填好的文件 → 依範本的欄位位置取值 → 在表格中核對、修改（明細表另外一張表）→ 逐條審核，依「必須補、建議補、請人確認、AI 未完成、規則設定錯誤、通過」顯示，可下載結果 JSON |

**AI 起草**（`audit/draft.py`）：只起草程式檢查和 AI 判斷；欄位用 JSON Schema 的 enum 限制在表單欄位中；
「和資料庫比對」需要資料表名稱，不讓 AI 選；AI 事實抽取結構複雜，在編輯器用 JSON 手動建立。
草稿一定經過使用者核對才儲存。用 ECN 試了 6 句（必填、條件必填、格式、只能選某些值、AI 判斷），結構都正確；
「明細表的數量不能是負數」這類規則，程式檢查看不了明細表裡的值，編輯器會提示改用 AI 判斷。

**取值**（`core/extract.py`）：填好的文件是在空白範本上填字，拿範本和填好的文件逐段比對，多出來的字就是填的值。
- 段落、表格的列、儲存格內的段落都依文字對應（不是直接用索引），所以多填幾段說明、明細表多加幾列，後面的位置仍對得上。
- 選項與勾選框：方框被換成 ■ ☑ ✓ V X 等符號、或方框旁多了這些符號，就算有勾；需／不需這類勾選格，那一格有任何字就算有勾。
- PDF：欄位框內多出來的字；有表單欄位（AcroForm）時直接用欄位的值。PDF 的勾選與明細表目前不自動取值，在核對表格手動填。
- 找不到位置、單選題勾了多個…寫在核對表格的「取值說明」欄。
- 目前只用程式產生的填寫樣本測試（`test_extract.py`：在 ECN 等真實範本上用 python-docx 填值再取回來）；
  還沒有實際填好的文件，手寫掃描檔不支援。

**目前看到的問題**：AI 判斷規則偏寬鬆。例如「變更說明要寫出具體原因」，填「改了」AI 仍判通過，
因為系統提示寫了「只有明確不符合才答 no；寫得簡短但具體仍算符合」（form-review 為了少誤判不通過而設）。
可以在規則的「不符合的寫法」加例子，或之後用實際文件調整提示詞。

## 和建立階段的銜接

| 建立階段 | 審核階段 |
|---|---|
| `FormSchema`（覆核完成、存在 SQLite） | `FormTemplate`（欄位定義檔）：`template_from_schema(schema)` 轉換 |
| `Field.id`（欄位樹上的流水號 f01、f02…） | 規則的 `fields`、表單的 `FieldValue.id` 用同一套；同名欄位也分得開。畫面上顯示路徑文字（`TemplateField.label`、`FieldValue.label`，例如「收件者／公司名稱」），不顯示流水號 |
| 表單種類名稱 | 規則檔與表單的 `form_type` |

型別對應：可複選的 `choice` → `multi_choice`；
`detail_table` → `table`（欄名取子欄位標籤，整張表是一個欄位值 `list[dict]`）。

規則寫好後，用 `python -m aieip.tools.check_rules 規則.json --form 表單名稱` 對照資料庫裡的欄位，
欄位 ID 打錯、參數缺漏、regex 錯都會列出來。

示範規則（`aieip/tests/audit_demo/`）是 form-review 的合成資料，欄位 ID 是英文（`subject`、`reason`…），
和實際表單的欄位名稱對不上，只用於單元測試；不以它做準確度評測（不符合實務）。

## 審核怎麼運作

1. 每條規則有 `executor`，三選一：
   - `program`：程式檢查，結果確定，可判「必須補」。
   - `ai`：問 AI 一個是／否問題（例如「設變原因夠不夠具體」）。
   - `ai_facts`：AI 只回答幾個「原文有沒有明確寫到」的事實，每個 yes 都要附原文；程式依 `derive` 表推出值，
     再用 `compare` 和表單比對。用在需要同時看多個欄位的規則，例如 ECN 等級一致性、佣金的發票與撥付金額。
     抽不到事實 → 請人確認（或依 `on_unsure: fail` 直接提示申請人補）。
2. AI 規則一次只問一條、只給相關欄位，回答 yes／no／unsure，答 no 要逐字引用原文。
3. 引用的原文在欄位裡找不到 → 改成「請人確認」。
4. AI 判不通過一律「建議補」；「必須補」只來自程式規則。
5. 規則本身寫錯（欄位 ID 對不上、參數缺漏、regex 錯、資料庫沒接）→「規則設定錯誤」，只影響那一條。
6. AI 引用的原文少於 4 個字不算證據（除非整個欄位就這麼短）；欄位內容裡的 `<fields>` 會換成全形，避免跳出標籤。
7. 金額可以帶單位（「3,200,000 元」「NT$」「３％」）；看不出是數字時回「請人確認」，不會判成算錯。
8. 每份審核結果記錄規則版本、prompt 版本、審核時間。

程式規則檢查類型：`required`、`at_least_one`、`not_placeholder`、`in_list`、`number_range`、
`product_equals`、`required_if`、`regex`、`lookup_match`（查資料庫，例如訂單、事前申請；見 `audit/program.py`）。
`ai_facts` 比對方式：`marked_equal`、`multiply_equals`（見 `audit/facts.py`）。

## 和 form-review 的差異

| 項目 | form-review | 這裡 |
|---|---|---|
| 模型呼叫 | 自己的 `OllamaClient.complete_json(system, user, schema)` | 共用 `aieip/core/llm/client.py`：`ask()` 新增 `system` 參數 |
| 設定 | 環境變數（`OLLAMA_MODEL`…） | `config.toml` 的 `[audit]`，沒寫的沿用 `[llm]`；`num_ctx` 4096 |
| 格式錯誤 | 重試一次 | 不重試，直接「AI 未完成」（temperature 0 重問只會得到同樣的回答，和建立階段一致） |
| 連不上模型 | 每條 AI 規則各自逾時 | 第一次連不上後，剩下的 AI 規則直接標「AI 未完成」，不再呼叫 |
| 進入點 | `review()` | `audit_form()`（`review` 在這個專案指建立階段的 AI 覆核） |
| 指令 | `scripts/*.py`、環境變數切換規則 | `python -m aieip.tools.check_rules／audit_one`，以參數切換；合成資料的評測不搬（不符合實務） |

`models.py`（原 `schemas.py`）的格式沒有改，規則檔、表單 JSON 可以和 form-review 互通。

## 示範資料（`aieip/tests/audit_demo/`）

| 表單 | 規則 | 測試表單 |
|---|---|---|
| ECN 設計變更 | `rules/ecn_demo.json`：7 程式＋2 AI＋1 事實抽取（舊的一題問完版 `ECN_GRADE_CONSISTENT` 預設關閉） | `forms/ecn_synthetic.json`，15 份 |
| 佣金申請 | `rules/commission_demo.json`：8 程式＋1 AI＋1 事實抽取 | `forms/commission_synthetic.json`，16 份 |

合成資料庫在 `db/`：`orders.json`（訂單）、`prior_apps.json`（已核准的事前申請）。之後換成 SQLite／ERP。

## 指令

```bash
pytest aieip/tests/test_audit.py                       # 不需要模型
python -m aieip.tools.check_rules                      # 檢查示範規則
python -m aieip.tools.audit_one NTDZ193                # 審核一份合成 ECN（--no-llm 只跑程式規則）
python -m aieip.tools.audit_one CP-2026-047            # 審核一份合成佣金申請
```

中文輸出亂碼時先設 `PYTHONIOENCODING=utf-8`。form-review 的初版測試報告在 `docs/experiments/2026-11-10/audit_report.md`。
