"""頁面：審核規則（每個表單種類一份）。用一句話描述規則 → AI 起草 → 在編輯器核對後儲存；也可以手動建立。"""
from __future__ import annotations

import json

import streamlit as st

from aieip.app.audit_ui import (EXEC_HELP, EXEC_ZH, SEV_ZH, TYPE_ZH, rule_to_state, state_to_rule,
                                table_warnings)
from aieip.app.common import PAGE_AUDIT, PAGE_UPLOAD
from aieip.core import store
from aieip.core.audit import RuleSet, get_client, template_from_schema, validate_ruleset
from aieip.core.audit.draft import CHECK_INFO, draft_rule, next_rule_id
from aieip.core.llm import LLMUnavailableError

st.title("🧾 審核規則")
st.caption("每個表單種類一份規則。用一句話描述規則，按「AI 起草」由 AI 填好草稿，核對後儲存；也可以手動建立。")

flash = st.session_state.pop("rules_flash", None)
if flash:
    st.success(flash)

items = store.list_form_types()
if not items:
    st.info("還沒有表單種類。先上傳空白範本、覆核欄位後，再回來建立審核規則。")
    if st.button("上傳範本"):
        st.switch_page(PAGE_UPLOAD)
    st.stop()

names = {it.id: it.name for it in items}
counts = store.rule_counts()
if st.session_state.get("audit_form_id") not in names:
    st.session_state["audit_form_id"] = items[0].id
form_id = st.selectbox("表單種類", list(names), key="audit_form_id",
                       format_func=lambda i: f"{names[i]}（{counts.get(i, 0)} 條規則）")
rec = store.load_form_type(form_id)
template = template_from_schema(rec.schema, rec.name)
ftypes = {f.id: f for f in template.fields}       # 欄位流水號 → 欄位定義（label 是路徑文字）


def fname(fid: str) -> str:
    """規則裡存的是欄位流水號，畫面上顯示欄位的路徑文字（例如「收件者／公司名稱」）。"""
    return ftypes[fid].label if fid in ftypes else f"{fid}（已不存在）"
ruleset = store.load_ruleset(form_id) or RuleSet(form_type=rec.name, rules=[])
rules = list(ruleset.rules)


def save(new_rules, msg: str) -> None:
    store.save_ruleset(form_id, RuleSet(form_type=rec.name, rules=new_rules))
    st.session_state["rules_flash"] = msg
    st.rerun()


def start_edit(index: int | None, rule: dict, notes: list[str] | None = None) -> None:
    st.session_state.update(rule_to_state(rule))
    st.session_state["rule_edit"] = {"form_id": form_id, "index": index, "notes": notes or []}
    st.rerun()


# ================================================================ 規則清單

problems = validate_ruleset(ruleset, template)
if problems:
    st.warning("下列規則和目前的欄位對不上（欄位被刪除了），審核時會顯示「規則設定錯誤」，請修改：\n\n"
               + "\n".join(f"- {p}" for p in problems))

editing = st.session_state.get("rule_edit")
if editing and editing["form_id"] != form_id:
    st.session_state.pop("rule_edit", None)
    editing = None

st.subheader(f"規則（{len(rules)} 條）")
if not rules:
    st.info("還沒有規則。在下方「新增規則」用一句話描述，例如「主旨一定要填」「變更說明要寫出具體原因」。")
else:
    widths = [0.7, 4, 1.3, 3, 1, 0.8, 0.8]
    head = st.columns(widths)
    for col, title in zip(head, ["啟用", "規則", "執行方式", "欄位", "不通過時", "", ""]):
        col.markdown(f"**{title}**")
    confirm = st.session_state.get("rule_confirm_delete")
    for i, r in enumerate(rules):
        c = st.columns(widths, vertical_alignment="center")
        on = c[0].checkbox("啟用", value=r.enabled, key=f"rule_on_{form_id}_{r.id}", label_visibility="collapsed")
        if on != r.enabled:
            rules[i] = r.model_copy(update={"enabled": on})
            save(rules, f"已{'啟用' if on else '停用'}規則 {r.id}")
        c[1].markdown(f"{r.text}  \n<small style='color:#888'>{r.id}</small>", unsafe_allow_html=True)
        c[2].write(EXEC_ZH[r.executor])
        c[3].write("、".join(fname(n) for n in r.fields))
        c[4].write(SEV_ZH[r.severity.value] if r.executor == "program" else "建議補")
        if c[5].button("編輯", key=f"rule_edit_{i}"):
            start_edit(i, r.model_dump(mode="json"))
        if c[6].button("刪除", key=f"rule_del_{i}"):
            st.session_state["rule_confirm_delete"] = (form_id, r.id)
            st.rerun()
        if confirm == (form_id, r.id):
            w = st.container(border=True)
            w.warning(f"確定要刪除規則「{r.text}」？")
            a, b, _ = w.columns([1, 1, 6])
            if a.button("確認刪除", key=f"rule_confirm_{i}", type="primary"):
                st.session_state.pop("rule_confirm_delete", None)
                save([x for x in rules if x.id != r.id], f"已刪除規則 {r.id}")
            if b.button("取消", key=f"rule_cancel_{i}"):
                st.session_state.pop("rule_confirm_delete", None)
                st.rerun()

# ================================================================ 新增規則

if not editing:
    with st.container(border=True):
        st.markdown("**新增規則**")
        text = st.text_area("用一句話描述規則", key="new_rule_text", height=80,
                            placeholder="例如：主旨一定要填；問題F選「是」的時候要填軟體變更；變更說明要寫出具體原因")
        b1, b2, _ = st.columns([1.2, 1, 5])
        rid = next_rule_id([r.id for r in rules])
        if b1.button("✨ AI 起草", type="primary", disabled=not text.strip()):
            try:
                with st.spinner("AI 起草中…"):
                    rule, notes = draft_rule(text.strip(), template, get_client(), rid)
            except LLMUnavailableError as e:
                st.error(f"{e}。可以改用「手動建立」。")
            else:
                if rule is None:
                    st.error("；".join(notes))
                else:
                    start_edit(None, rule.model_dump(mode="json"), notes)
        if b2.button("手動建立"):
            start_edit(None, {"id": rid, "text": text.strip(), "executor": "program", "fields": [],
                              "check": {"kind": "required", "params": {}}, "severity": "must"})

# ================================================================ 編輯器

if editing:
    idx = editing["index"]
    box = st.container(border=True)
    box.markdown(f"**{'編輯規則' if idx is not None else '新增規則（核對後儲存）'}**")
    if editing["notes"]:
        box.warning("AI 起草的規則有下列問題，請修改：\n\n" + "\n".join(f"- {n}" for n in editing["notes"]))
    a, b = box.columns([1, 4])
    a.text_input("規則代號", key="re_id", help="審核結果用這個代號對應規則；同一份規則中不能重複")
    b.text_input("規則原文", key="re_text", help="使用者描述的規則，審核結果會顯示這段文字")
    box.radio("執行方式", list(EXEC_ZH), key="re_exec", horizontal=True, format_func=EXEC_ZH.get)
    box.caption(EXEC_HELP[st.session_state["re_exec"]])
    box.multiselect("用到的欄位", list(ftypes), key="re_fields",
                    format_func=lambda n: f"{fname(n)}（{TYPE_ZH.get(ftypes[n].type, ftypes[n].type)}）",
                    help="欄位以欄位樹上的路徑顯示。有順序之分的檢查（相乘要相等、某欄有填時其他欄要填）依選的順序")
    ex = st.session_state["re_exec"]
    if ex == "program":
        kind = box.selectbox("檢查方式", list(CHECK_INFO), key="re_kind",
                             format_func=lambda k: f"{CHECK_INFO[k][0]}：{CHECK_INFO[k][1]}")
        if kind == "not_placeholder":
            box.text_input("不接受的字（頓號分隔）", key="re_words")
        elif kind == "in_list":
            opts = [o for n in st.session_state["re_fields"] for o in ftypes[n].options]
            box.text_input("允許的值（頓號分隔）", key="re_allowed",
                           help=f"欄位的選項：{'、'.join(opts)}" if opts else None)
        elif kind == "number_range":
            c1, c2 = box.columns(2)
            c1.text_input("下限（可空白）", key="re_min")
            c2.text_input("上限（可空白）", key="re_max")
        elif kind == "product_equals":
            c1, c2 = box.columns(2)
            c1.checkbox("第 1 個欄位是百分比（例如佣金 3%）", key="re_percent")
            c2.text_input("容許誤差（預設 0.5）", key="re_tol")
        elif kind == "required_if":
            box.text_input("第 1 個欄位等於這個值時才檢查（空白＝有填就檢查）", key="re_equals")
        elif kind == "regex":
            box.text_input("正規表示式（整個值要完全符合）", key="re_pattern", placeholder=r"例如 \d{4}/\d{2}/\d{2}")
        elif kind == "lookup_match":
            box.text_area("參數（JSON）", key="re_lookup", height=160,
                          help="table：資料表名稱；key_field：表單欄位；key_column：表的欄位；"
                               "match：{表單欄位: 表的欄位}；when_field／when_equals（選填）")
        box.radio("不通過時", ["must", "suggest"], key="re_sev", horizontal=True, format_func=SEV_ZH.get,
                  help="必須補：申請人一定要改才能送出；建議補：提醒申請人")
    elif ex == "ai":
        box.text_area("要問 AI 的問題（答「是」代表符合規則）", key="re_question", height=80)
        c1, c2 = box.columns(2)
        c1.text_area("符合規則的寫法（選填，一行一個）", key="re_good", height=90)
        c2.text_area("不符合的寫法（選填，一行一個）", key="re_bad", height=90)
        box.caption("AI 判不通過一律是「建議補」。")
    else:
        box.text_area("事實、對照表、比對方式（JSON）", key="re_facts", height=260,
                      help="facts：要問 AI 的事實；derive：依事實的 yes／no 推出值（由上往下第一列吻合的勝出）；"
                           "compare：推出的值和表單怎麼比（marked_equal、multiply_equals）；"
                           "on_unsure：事實抽不到時 ask_human（請人確認）或 fail（提示申請人補）")
        box.caption("AI 判不通過一律是「建議補」。")
    box.text_input("不通過時給申請人看的提示", key="re_msg")
    c1, c2 = box.columns([3, 1])
    c1.text_input("出處（選填，例如規章編號）", key="re_source")
    c2.checkbox("啟用", key="re_enabled")

    rule, errs = state_to_rule(st.session_state, rec.name, template)
    if rule is not None and any(r.id == rule.id for i, r in enumerate(rules) if i != idx):
        errs, rule = [f"規則代號 {rule.id} 已經有了，請換一個"], None
    for w in table_warnings(rule, template) if rule is not None else []:
        box.warning(w)
    if errs:
        box.error("還不能儲存：\n\n" + "\n".join(f"- {e}" for e in errs))
    s1, s2, _ = box.columns([1, 1, 6])
    if s1.button("儲存規則", type="primary", disabled=rule is None):
        new = list(rules)
        if idx is None:
            new.append(rule)
        else:
            new[idx] = rule
        st.session_state.pop("rule_edit", None)
        st.session_state.pop("new_rule_text", None)
        save(new, f"已儲存規則 {rule.id}")
    if s2.button("取消"):
        st.session_state.pop("rule_edit", None)
        st.rerun()

# ================================================================ 匯入／匯出、下一步

with st.expander("匯入／匯出規則檔（JSON）"):
    st.download_button("下載規則檔", ruleset.model_dump_json(indent=1).encode("utf-8"),
                       file_name=f"{rec.name}_rules.json", mime="application/json", disabled=not rules)
    up = st.file_uploader("匯入規則檔（會取代目前的規則）", type=["json"], key=f"rules_upload_{form_id}")
    if up is not None:
        try:
            got = RuleSet.model_validate(json.loads(up.getvalue().decode("utf-8")))
        except (ValueError, UnicodeDecodeError) as e:
            st.error(f"規則檔格式不對：{e}")
        else:
            got = RuleSet(form_type=rec.name,
                          rules=[r.model_copy(update={"form_type": rec.name}) for r in got.rules])
            probs = validate_ruleset(got, template)
            st.write(f"規則檔有 {len(got.rules)} 條規則。")
            if probs:
                st.warning("下列規則和這個表單種類的欄位對不上（仍可匯入，之後再修改）：\n\n"
                           + "\n".join(f"- {p}" for p in probs))
            if st.button("取代目前的規則", type="primary"):
                save(got.rules, f"已匯入 {len(got.rules)} 條規則")

if rules and st.button("用這份規則審核文件 →"):
    st.switch_page(PAGE_AUDIT)
