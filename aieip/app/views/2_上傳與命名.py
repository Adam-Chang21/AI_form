"""頁面：上傳範本與命名。"""
from __future__ import annotations

import time
from pathlib import Path

import streamlit as st

from aieip.app.common import PAGE_LIST, PAGE_REVIEW, draft_from_upload
from aieip.core import store
from aieip.core.llm import LLMUnavailableError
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
        # 錯誤要在狀態區塊結束後才顯示並 st.stop()：在區塊內呼叫 st.stop() 時，執行中的提示不會消失，看起來像卡住
        failure = None
        t0 = time.perf_counter()
        with st.status("解析範本、偵測欄位並進行 AI 判斷中…", expanded=True) as status:
            bar = st.progress(0.0, text="準備中")
            info = st.empty()
            # AI 判斷的第一題開始計時，用來估計剩餘時間（解析與規則偵測很快，不列入）
            ai_start: list[float] = []

            def show(text: str, done: int, total: int) -> None:
                now = time.perf_counter()
                if total <= 0:
                    bar.progress(0.0, text=text)
                else:
                    if not ai_start:
                        ai_start.append(now)
                    bar.progress(min(done / total, 1.0), text=f"{text}（第 {min(done + 1, total)} / {total} 題）"
                                 if done < total else f"{text}（共 {total} 題）")
                line = f"已經過 {now - t0:.0f} 秒"
                if total > 0 and 0 < done < total:
                    per = (now - ai_start[0]) / done
                    line += f"，平均每題 {per:.1f} 秒，預估還需要約 {per * (total - done):.0f} 秒"
                info.caption(line)

            try:
                draft = draft_from_upload(name.strip(), uploaded.name, uploaded.getvalue(), progress=show)
            except ParseError as e:
                failure = str(e)
            except LLMUnavailableError as e:
                failure = f"AI 判斷無法完成，未建立欄位草稿。{e}"
            elapsed = time.perf_counter() - t0
            status.update(label="解析失敗" if failure else f"解析完成，共花了 {elapsed:.0f} 秒",
                          state="error" if failure else "complete")
        if failure:
            st.error(failure)
            st.stop()
        draft["elapsed"] = elapsed
        st.session_state["draft"] = draft
        st.switch_page(PAGE_REVIEW)
