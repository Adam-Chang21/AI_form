"""頁面：表單種類清單（新增、編輯、刪除）。"""
from __future__ import annotations

import streamlit as st

from aieip.app.common import PAGE_REVIEW, PAGE_UPLOAD, draft_from_record
from aieip.core import store
from aieip.core.parsers import ParseError

st.title("📋 表單種類清單")

flash = st.session_state.pop("flash", None)
if flash:
    st.success(flash)

if st.button("➕ 新增表單種類", type="primary"):
    st.session_state.pop("draft", None)
    st.switch_page(PAGE_UPLOAD)

items = store.list_form_types()
if not items:
    st.info("尚未建立任何表單種類。按「新增表單種類」上傳空白範本開始。")
    st.stop()

FORMAT_NAMES = {"docx": "Word", "xlsx": "Excel", "pdf": "PDF"}
widths = [3, 4, 1.2, 1, 2.2, 1, 1]
head = st.columns(widths)
for col, title in zip(head, ["名稱", "原始檔名", "格式", "欄位數", "更新時間", "", ""]):
    col.markdown(f"**{title}**")

confirm_id = st.session_state.get("confirm_delete")
for it in items:
    c = st.columns(widths, vertical_alignment="center")
    c[0].write(it.name)
    c[1].write(it.source_filename)
    c[2].write(FORMAT_NAMES.get(it.source_format, it.source_format))
    c[3].write(it.field_count)
    c[4].write(it.updated_at.replace("T", " "))
    if c[5].button("編輯", key=f"edit_{it.id}"):
        rec = store.load_form_type(it.id)
        if rec is None:
            st.error("找不到這個表單種類，可能已被刪除。")
        else:
            try:
                st.session_state["draft"] = draft_from_record(rec)
            except ParseError as e:
                st.error(str(e))
            else:
                st.switch_page(PAGE_REVIEW)
    if c[6].button("刪除", key=f"del_{it.id}"):
        st.session_state["confirm_delete"] = it.id
        st.rerun()
    if confirm_id == it.id:
        w = st.container(border=True)
        w.warning(f"確定要刪除「{it.name}」？此動作無法復原。")
        a, b, _ = w.columns([1, 1, 6])
        if a.button("確認刪除", key=f"confirm_{it.id}", type="primary"):
            store.delete_form_type(it.id)
            st.session_state.pop("confirm_delete", None)
            st.session_state["flash"] = f"已刪除「{it.name}」"
            st.rerun()
        if b.button("取消", key=f"cancel_{it.id}"):
            st.session_state.pop("confirm_delete", None)
            st.rerun()
