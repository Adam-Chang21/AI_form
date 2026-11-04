"""頁面：上傳範本與命名。"""
from __future__ import annotations

import time
from pathlib import Path

import streamlit as st

from aieip.app.common import PAGE_LIST, PAGE_REVIEW, draft_from_upload
from aieip.core import store
from aieip.core.parsers import SUPPORTED, ParseError

st.title("⬆️ 上傳與命名")
st.caption("上傳空白範本（Word .docx、Excel .xlsx、PDF .pdf），並為表單種類取名。")

name = st.text_input("表單名稱", placeholder="例如：請假單", max_chars=50)
uploaded = st.file_uploader("空白範本", type=[ext.lstrip(".") for ext in SUPPORTED])

if uploaded is not None and Path(uploaded.name).suffix.lower() == ".pdf":
    st.info("若有原始 Word / Excel 檔，建議直接上傳原檔，偵測會更準確。")

left = right = st.container(horizontal=True)
start = left.button("開始解析", type="primary", disabled=uploaded is None)
if right.button("返回清單"):
    st.switch_page(PAGE_LIST)

if start:
    errors = []
    if not name.strip():
        errors.append("請輸入表單名稱")
    elif store.name_exists(name):
        errors.append(f"表單名稱「{name.strip()}」已存在，請換一個名稱")
    if uploaded is None:
        errors.append("請上傳範本檔案")
    for e in errors:
        st.error(e)
    if not errors:
        with st.spinner("解析範本並偵測欄位中…"):
            t0 = time.perf_counter()
            try:
                draft = draft_from_upload(name.strip(), uploaded.name, uploaded.getvalue())
            except ParseError as e:
                st.error(str(e))
                st.stop()
            elapsed = time.perf_counter() - t0
        draft["elapsed"] = elapsed
        st.session_state["draft"] = draft
        st.switch_page(PAGE_REVIEW)
