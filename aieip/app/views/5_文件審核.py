"""頁面：文件審核。上傳填好的文件 → 依範本的欄位位置取值 → 使用者核對、修改 → 依審核規則逐條檢查。"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import streamlit as st

from aieip.app.audit_ui import EXEC_ZH, TYPE_ZH, text_to_value, value_to_text
from aieip.app.common import PAGE_RULES
from aieip.core import store
from aieip.core.audit import (FilledForm, Status, audit_form, get_client, load_db,
                              template_from_schema)
from aieip.core.audit.validate import rule_field_ids
from aieip.core.config import PROJECT_ROOT, section
from aieip.core.extract import extract_values
from aieip.core.parsers import ParseError, parse_bytes

DEBUG = bool(section("ui").get("debug", False))   # 除錯模式：顯示規則代號、耗時、模型

st.title("✅ 文件審核")
st.caption("上傳填好的文件，系統依範本的欄位位置取值；核對、修改取到的值之後，依審核規則逐條檢查。")

items = store.list_form_types()
counts = store.rule_counts()
if not items:
    st.info("還沒有表單種類。")
    st.stop()
names = {it.id: it.name for it in items}
if st.session_state.get("audit_form_id") not in names:
    st.session_state["audit_form_id"] = next((i for i in names if counts.get(i)), items[0].id)
form_id = st.selectbox("表單種類", list(names), key="audit_form_id",
                       format_func=lambda i: f"{names[i]}（{counts.get(i, 0)} 條規則）")
rec = store.load_form_type(form_id)
ruleset = store.load_ruleset(form_id)
enabled = [r for r in (ruleset.rules if ruleset else []) if r.enabled]
if not enabled:
    st.warning("這個表單種類還沒有啟用的審核規則。")
    if st.button("建立審核規則"):
        st.switch_page(PAGE_RULES)
    st.stop()

FORMATS = {"docx": "Word（.docx）", "xlsx": "Excel（.xlsx）", "pdf": "PDF（.pdf）"}
uploaded = st.file_uploader(f"填好的文件（{FORMATS[rec.source_format]}，和範本同一種格式）",
                            type=[rec.source_format], key=f"filled_{form_id}")
if uploaded is None:
    st.stop()

# ================================================================ 取值

doc_key = (form_id, uploaded.file_id)
cur = st.session_state.get("audit_doc")
if cur is None or cur["key"] != doc_key:
    data = uploaded.getvalue()
    try:
        with st.spinner("讀取文件、取值中…"):
            if rec.source_format == "pdf":
                ex = extract_values(rec.schema, rec.template_bytes, data, doc_id=Path(uploaded.name).stem)
            else:
                tpl = parse_bytes(rec.template_bytes, rec.source_filename)
                fil = parse_bytes(data, uploaded.name)
                ex = extract_values(rec.schema, tpl, fil, doc_id=Path(uploaded.name).stem)
    except ParseError as e:
        st.error(f"無法讀取文件：{e}")
        st.stop()
    cur = {"key": doc_key, "form": ex.form, "notes": ex.notes, "result": None, "ver": 0}
    st.session_state["audit_doc"] = cur
form: FilledForm = cur["form"]
notes: dict[str, str] = cur["notes"]

used = {fid for r in enabled for fid in rule_field_ids(r)}
st.subheader("核對取到的值")
st.caption("值是依範本的欄位位置自動取的，請核對；取錯或沒取到的直接在表格裡改。勾選框填「已勾選」或留空；"
           "複選題用頓號分隔。")
only_used = st.toggle("只顯示規則用到的欄位", value=True, key="audit_only_used")
filled_n = sum(not f.is_empty() for f in form.fields)
st.caption(f"取到 {filled_n}／{len(form.fields)} 個欄位的值。" +
           (f"⚠️ {len(notes)} 個欄位需要確認（見「取值說明」）。" if notes else ""))

plain = [f for f in form.fields if f.type != "table" and (not only_used or f.id in used)]
tables = [f for f in form.fields if f.type == "table" and (not only_used or f.id in used)]
df = pd.DataFrame({"編號": [f.id for f in plain], "欄位": [f.label or f.id for f in plain],
                   "型別": [TYPE_ZH.get(f.type, f.type) for f in plain],
                   "值": [value_to_text(f) for f in plain], "取值說明": [notes.get(f.id, "") for f in plain]})
edited = st.data_editor(df, key=f"audit_values_{cur['ver']}", hide_index=True, num_rows="fixed",
                        use_container_width=True, disabled=["欄位", "型別", "取值說明"],
                        column_config={"編號": None,             # 欄位流水號：後台內部編號，不顯示
                                       "值": st.column_config.TextColumn(width="large")})
by_id = {f.id: f for f in form.fields}
for _, row in edited.iterrows():
    by_id[row["編號"]] = text_to_value(by_id[row["編號"]], row["值"])

columns = {f.id: f.columns for f in template_from_schema(rec.schema, rec.name).fields}
for f in tables:
    with st.expander(f"明細表：{f.label or f.id}（{len(f.value or [])} 列）" + (f"　⚠️ {notes[f.id]}" if f.id in notes else ""),
                     expanded=bool(f.value)):
        tdf = pd.DataFrame(f.value or [], columns=columns.get(f.id) or None).fillna("")
        tedit = st.data_editor(tdf, key=f"audit_table_{cur['ver']}_{f.id}", num_rows="dynamic", hide_index=True,
                               use_container_width=True)
        rows = [{k: str(v) for k, v in r.items()} for r in tedit.to_dict("records")
                if any(str(v).strip() for v in r.values())]
        by_id[f.id] = by_id[f.id].model_copy(update={"value": rows or None})
form = form.model_copy(update={"fields": [by_id[f.id] for f in form.fields]})

# ================================================================ 審核

n_ai = sum(r.executor != "program" for r in enabled)
st.subheader("審核")
st.caption(f"共 {len(enabled)} 條規則。" + (f"其中 {n_ai} 條由 AI 讀內容判斷，每條約需數秒。" if n_ai else ""))
if st.button("開始審核", type="primary"):
    db_dir = section("audit").get("db_dir")
    db = load_db(PROJECT_ROOT / db_dir) if db_dir and (PROJECT_ROOT / db_dir).exists() else None
    errors: list[str] = []
    with st.spinner("審核中…" + (f"（AI 要判斷 {n_ai} 條，每條數秒）" if n_ai else "")):
        result = audit_form(form, store.load_ruleset(form_id), get_client() if n_ai else None, errors, db)
    cur["result"] = result.model_dump(mode="json")
    cur["audited_form"] = form.model_dump(mode="json")

if cur.get("result"):
    from aieip.core.audit import ReviewResult, Severity
    res = ReviewResult.model_validate(cur["result"])
    rule_by_id = {r.id: r for r in store.load_ruleset(form_id).rules}
    if cur.get("audited_form") != form.model_dump(mode="json"):
        st.info("取到的值在審核後改過了，結果可能不是最新的，請再按一次「開始審核」。")

    def _is(r, sev):
        return r.status == Status.FAIL and r.severity == sev

    must = [r for r in res.results if _is(r, Severity.MUST)]
    suggest = [r for r in res.results if _is(r, Severity.SUGGEST)]
    unsure = [r for r in res.results if r.status == Status.UNSURE]
    broken = [r for r in res.results if r.status in (Status.AI_FAILED, Status.RULE_ERROR)]
    passed = [r for r in res.results if r.status in (Status.PASS, Status.SKIPPED)]

    # 一句話結論：主管先看這裡
    rest = "、".join(t for t in (f"{len(suggest)} 項建議補" if suggest else "",
                                 f"{len(unsure)} 項需要您判斷" if unsure else "") if t)
    if must:
        st.error(f"**不通過**：有 {len(must)} 項必須補，請退回申請人補齊。" + (f"另有{rest}。" if rest else ""))
    elif rest:
        st.warning(f"**沒有必須補的項目**，但有{rest}，請看下方說明。")
    elif not broken:
        st.success(f"**通過**：{len(passed)} 條規則全部符合。")
    if broken:
        st.warning(f"有 {len(broken)} 條規則沒有檢查完成（AI 沒有回應或規則設定有問題），請由人工判斷這幾條，"
                   "或請系統管理者處理後再審核一次。")

    def _facts_lines(r, rule) -> list[str]:
        q = {x.id: x.question for x in (rule.facts if rule else [])}
        ans = {"yes": "有寫到", "no": "沒有寫到"}
        return [f"- {q.get(k, k)}　→　**{ans.get(v, '看不出來')}**" for k, v in r.facts.items()]

    def _show(r, head: str, expanded: bool):
        rule = rule_by_id.get(r.rule_id)
        title = r.message or (rule.text if rule else r.rule_id)
        with st.expander(f"{head}　{title}", expanded=expanded):
            if r.evidence and r.executor == "program":
                st.markdown(f"**檢查結果**：{r.evidence}")
            elif r.evidence:
                st.markdown(f"**原文**：「{r.evidence}」")
            if r.facts:
                st.markdown("**AI 從原文確認的事實**：\n" + "\n".join(_facts_lines(r, rule))
                            + (f"\n\n依這些事實，應該是 **{r.derived}**。" if r.derived is not None else ""))
            elif r.reason and r.status != Status.RULE_ERROR:
                st.markdown(f"**{'AI 的理由' if r.executor != 'program' else '說明'}**：{r.reason}")
            if rule and rule.text and rule.text != title:
                st.caption(f"規則原文：{rule.text}")
            if DEBUG:
                st.caption(f"規則 {r.rule_id}・{EXEC_ZH[r.executor]}"
                           + (f"・欄位：{'、'.join(by_id[n].label if n in by_id else n for n in rule.fields)}"
                              if rule else "")
                           + (f"・{r.latency_ms / 1000:.1f} 秒" if r.latency_ms else "")
                           + (f"・{r.reason}" if r.reason else ""))

    for r in must:
        _show(r, "❌ 必須補", True)
    for r in suggest:
        _show(r, "⚠️ 建議補", True)
    for r in unsure:
        _show(r, "❓ 需要您判斷", True)
    for r in broken:
        _show(r, "⏳ 沒有檢查完成", False)
    if passed:
        with st.expander(f"✅ 已通過的規則（{len(passed)} 條）"):
            for r in passed:
                rule = rule_by_id.get(r.rule_id)
                st.markdown(f"- {rule.text if rule else r.rule_id}")

    if DEBUG:
        st.caption(f"規則版本 {res.ruleset_version}・模型 {res.model or '（只跑程式規則）'}・審核時間 {res.reviewed_at}・"
                   f"共 {res.total_ms / 1000:.1f} 秒")
    st.download_button("下載審核結果（JSON）",
                       json.dumps({"form": cur.get("audited_form"), "result": cur["result"]}, ensure_ascii=False,
                                  indent=1).encode("utf-8"),
                       file_name=f"{form.doc_id}_審核結果.json", mime="application/json")
