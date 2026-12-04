"""表單範本建立與審核 — Streamlit 入口。

執行：streamlit run aieip/app/streamlit_app.py
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import streamlit as st  # noqa: E402

st.set_page_config(page_title="表單範本建立與審核", page_icon="📝", layout="wide")

pages = {
    "範本建立": [
        st.Page("views/1_表單種類清單.py", title="表單種類清單", icon="📋", default=True),
        st.Page("views/2_上傳與命名.py", title="上傳與命名", icon="⬆️"),
        st.Page("views/3_欄位覆核.py", title="欄位覆核", icon="🔍"),
    ],
    "審核": [
        st.Page("views/4_審核規則.py", title="審核規則", icon="🧾"),
        st.Page("views/5_文件審核.py", title="文件審核", icon="✅"),
    ],
}
st.navigation(pages).run()
