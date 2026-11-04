"""頁面：欄位覆核（規格第 7 節）。左側範本預覽，右側欄位編輯表格；可手動新增、儲存或放棄。"""
from __future__ import annotations

import streamlit as st

from aieip.app.common import (
    CHILD_COLUMNS, FORMAT_LABELS, PAGE_LIST, PAGE_UPLOAD, TYPE_LABELS, TYPE_FROM_LABEL, apply_children_df,
    apply_df, children_to_df, fields_to_df, manual_field, next_field_id, schema_from_draft, uncertain_ids,
)
from aieip.app.preview import format_location, render_html, render_pdf_pages, scroll_box
from aieip.core import store
from aieip.core.detect import infer_anchor, llm_hooks
from aieip.core.ir import Document, Paragraph, Table
from aieip.core.models import Location
from aieip.core.schema import validate_schema

draft: dict | None = st.session_state.get("draft")
if draft is None:
    st.title("🔍 欄位覆核")
    st.info("目前沒有正在覆核的表單。請先上傳範本，或從清單選擇要編輯的表單種類。")
    a = b = st.container(horizontal=True)
    if a.button("上傳範本"):
        st.switch_page(PAGE_UPLOAD)
    if b.button("返回清單"):
        st.switch_page(PAGE_LIST)
    st.stop()

doc: Document = draft["doc"]
is_pdf = doc.source_format == "pdf"

st.title("🔍 欄位覆核")
mode = "編輯" if draft["form_id"] else "新增"
info = f"{mode}・原始檔：{draft['filename']}・偵測到 {len(draft['fields'])} 個欄位"
if draft.get("elapsed") is not None:
    info += f"・解析＋偵測 {draft['elapsed']:.2f} 秒"
st.caption(info)

# 解析時的注意事項
for w in doc.warnings:
    st.warning(w)
for e in st.session_state.pop("save_errors", []):
    st.error(e)

name = st.text_input("表單名稱", value=draft["name"], key=f"name_{draft['token']}")

# 【LLM-H3】建議新增的欄位（本版為空）
suggestions = llm_hooks.find_missing_fields(doc, [])
if suggestions:
    with st.expander(f"建議新增的欄位（{len(suggestions)}）", expanded=True):
        for s in suggestions:
            st.write(f"- {s.label}（{TYPE_LABELS.get(s.type, s.type)}）")

# ---- 版面設定：預覽框大小可調 ----
with st.expander("🖥️ 版面設定（預覽大小）", expanded=False):
    v1, v2, v3 = st.columns(3)
    layout = v1.radio("排列方式", ["左右並排", "上下排列"], horizontal=True, key="pv_layout",
                      help="範本較寬（例如 Excel 欄位很多）時，建議改為上下排列")
    ratio = v2.slider("預覽寬度（%）", 30, 75, 50, step=5, key="pv_ratio", disabled=layout != "左右並排")
    pv_height = v3.slider("預覽最大高度（px）", 400, 2000, 900, step=50, key="pv_height")

if layout == "左右並排":
    left, right = st.columns([ratio, 100 - ratio], gap="medium")
else:
    left, right = st.container(), st.container()   # 依建立順序：預覽在上、欄位在下

# ================================================================ 右側：欄位編輯表格
with right:
    st.subheader("欄位")
    base_key = f"base_df_{draft['editor_ver']}"
    if base_key not in draft:
        draft[base_key] = fields_to_df(draft)
    edited = st.data_editor(
        draft[base_key],
        key=f"editor_{draft['token']}_{draft['editor_ver']}",
        hide_index=True,
        num_rows="fixed",
        height=36 * (len(draft[base_key]) + 1) + 3,      # 全部列都顯示，不在表格內捲動
        column_config={
            "編號": st.column_config.TextColumn(disabled=True, width="small"),
            "啟用": st.column_config.CheckboxColumn(help="取消勾選代表誤判，儲存時不納入", width="small"),
            "標籤": st.column_config.TextColumn(required=True),
            "型別": st.column_config.SelectboxColumn(options=list(TYPE_LABELS.values()), required=True,
                                                   width="small"),
            "格式": st.column_config.SelectboxColumn(options=list(FORMAT_LABELS.values()), required=True,
                                                   width="small"),
            "選項": st.column_config.TextColumn(help="以頓號或逗號分隔；僅選項型別使用"),
            "多選": st.column_config.CheckboxColumn(help="僅選項型別使用", width="small"),
            "必填": st.column_config.CheckboxColumn(width="small"),
            "位置": st.column_config.TextColumn(disabled=True),
            "偵測依據": st.column_config.TextColumn(disabled=True),
            "備註": st.column_config.TextColumn(disabled=True),
        },
    )
    apply_df(draft, edited)
    st.caption("🟠 型別不確定的欄位：請確認型別。取消「啟用」代表誤判，儲存時不納入。")

    # ---- 明細表子欄位 ----
    details = [f for f in draft["fields"] if f.type == "detail_table"]
    if details:
        st.markdown("**明細表子欄位**")
        detail_by_id = {f.id: f for f in details}
        pick_id = st.selectbox("選擇明細表", list(detail_by_id),
                               format_func=lambda i: f"{i}　{detail_by_id[i].label}",
                               key=f"detail_pick_{draft['token']}_{draft['editor_ver']}")
        pick = detail_by_id[pick_id]
        ckey = f"child_df_{pick.id}_{draft['editor_ver']}"
        if ckey not in draft:
            draft[ckey] = children_to_df(pick)
        child_edited = st.data_editor(
            draft[ckey], key=f"child_editor_{draft['token']}_{pick.id}_{draft['editor_ver']}", hide_index=True,
            num_rows="dynamic",
            column_config={
                "編號": st.column_config.TextColumn(disabled=True),
                "標籤": st.column_config.TextColumn(required=True),
                "型別": st.column_config.SelectboxColumn(
                    options=[v for k, v in TYPE_LABELS.items() if k != "detail_table"], default="文字"),
                "格式": st.column_config.SelectboxColumn(options=list(FORMAT_LABELS.values()), default="無"),
                "必填": st.column_config.CheckboxColumn(default=False),
            },
        )
        apply_children_df(pick, child_edited[CHILD_COLUMNS])
        if pick.blank_rows:
            st.caption(f"範本中的空白列數：{pick.blank_rows}")

    # ---- 手動新增欄位 ----
    highlight = None
    with st.expander("➕ 新增欄位", expanded=False):
        c1, c2 = st.columns([3, 2])
        new_label = c1.text_input("標籤", key="new_label")
        new_type_label = c2.selectbox("型別", [v for k, v in TYPE_LABELS.items() if k != "detail_table"],
                                      key="new_type")
        tables = [(i, b) for i, b in enumerate(doc.blocks) if isinstance(b, Table)]
        paras = [(i, b) for i, b in enumerate(doc.blocks) if isinstance(b, Paragraph)]
        modes = []
        if tables:
            modes.append("表格儲存格")
        if paras:
            modes.append("段落")
        if is_pdf:
            modes.append("頁面區域（PDF）")
        new_loc: Location | None = None
        loc_error = None
        if not modes:
            st.info("範本中沒有可選擇的位置。")
        else:
            how = st.radio("位置", modes, horizontal=True, key="new_mode")
            if how == "表格儲存格":
                table_by_block = dict(tables)

                def _tname(i):
                    b = table_by_block[i]
                    s = f"T{doc.table_number(i)}"
                    if b.sheet_name:
                        s += f"（{b.sheet_name}）"
                    if b.page is not None:
                        s += f"（第 {b.page + 1} 頁）"
                    return s
                t1, t2, t3 = st.columns(3)
                bi = t1.selectbox("表格", list(table_by_block), format_func=_tname, key="new_table")
                tb = table_by_block[bi]
                r = t2.selectbox("列", list(range(1, tb.n_rows + 1)), key=f"new_row_{bi}")
                c = t3.selectbox("欄", list(range(1, tb.n_cols + 1)), key=f"new_col_{bi}")
                cell = tb.cell_at(r - 1, c - 1)
                if cell is None:
                    loc_error = "這個位置沒有儲存格"
                else:
                    new_loc = Location(block=bi, row=cell.row, col=cell.col, page=tb.page, bbox=cell.bbox)
                    if (cell.row, cell.col) != (r - 1, c - 1):
                        st.caption(f"此格屬於合併儲存格，位置為 {format_location(doc, new_loc)}")
                    if cell.text.strip():
                        st.caption(f"儲存格內容：{cell.text[:40]}")
            elif how == "段落":
                para_by_block = dict(paras)
                bi = st.selectbox(
                    "段落", list(para_by_block),
                    format_func=lambda i: (f"段落 {doc.paragraph_number(i)}"
                                           + (f"（第 {para_by_block[i].page + 1} 頁）"
                                              if para_by_block[i].page is not None else "")
                                           + f"：{para_by_block[i].text[:30]}"),
                    key="new_para")
                pb = para_by_block[bi]
                new_loc = Location(block=bi, page=pb.page, bbox=pb.bbox)
            else:
                w_h = doc.page_sizes
                pno = st.selectbox("頁碼", list(range(len(w_h))), format_func=lambda p: f"第 {p + 1} 頁",
                                   key="new_page")
                pw, ph = w_h[pno]
                st.caption(f"座標單位為 point，原點在頁面左上角；頁面大小 {pw:.0f} × {ph:.0f}。預覽中以紅框顯示。")
                q1, q2, q3, q4 = st.columns(4)
                x0 = q1.number_input("左 x0", 0.0, float(pw), 72.0, step=5.0, key="new_x0")
                top = q2.number_input("上 top", 0.0, float(ph), 72.0, step=5.0, key="new_top")
                x1 = q3.number_input("右 x1", 0.0, float(pw), min(272.0, float(pw)), step=5.0, key="new_x1")
                bottom = q4.number_input("下 bottom", 0.0, float(ph), 92.0, step=5.0, key="new_bottom")
                if x1 <= x0 or bottom <= top:
                    loc_error = "右邊界需大於左邊界、下邊界需大於上邊界"
                else:
                    new_loc = Location(page=pno, bbox=(x0, top, x1, bottom))
                    highlight = (pno, (x0, top, x1, bottom))
        if loc_error:
            st.warning(loc_error)
        if new_loc is not None:
            anchor = infer_anchor(doc, new_loc)
            st.caption(f"位置：{format_location(doc, new_loc)}　｜　自動推算的錨點標籤："
                       f"{anchor.label_text if anchor else '（無）'}")
        if st.button("加入欄位", disabled=new_loc is None):
            if not new_label.strip():
                st.warning("請輸入標籤")
            else:
                fid = next_field_id(draft["fields"])
                f = manual_field(fid, new_label, TYPE_FROM_LABEL[new_type_label], new_loc, infer_anchor(doc, new_loc))
                draft["fields"].append(f)
                draft["enabled"][fid] = True
                draft["editor_ver"] += 1
                for k in ("new_label",):
                    st.session_state.pop(k, None)
                st.rerun()

    # ---- 儲存／放棄 ----
    st.divider()
    s1 = s2 = st.container(horizontal=True)
    if s1.button("💾 儲存", type="primary"):
        schema = schema_from_draft(draft, name)
        errors = validate_schema(schema, doc, store.existing_names(exclude_id=draft["form_id"]))
        if errors:
            st.session_state["save_errors"] = errors
            st.rerun()
        try:
            store.save_form_type(schema.name, draft["source"], schema, form_id=draft["form_id"])
        except store.DuplicateNameError as e:
            st.session_state["save_errors"] = [str(e)]
            st.rerun()
        st.session_state.pop("draft", None)
        st.session_state["flash"] = f"已儲存「{schema.name}」（{len(schema.fields)} 個欄位）"
        st.switch_page(PAGE_LIST)
    if s2.button("放棄"):
        st.session_state.pop("draft", None)
        st.session_state["flash"] = "已放棄，未寫入任何資料"
        st.switch_page(PAGE_LIST)

# ================================================================ 左側：範本預覽
with left:
    st.subheader("範本預覽")
    enabled_fields = [f for f in draft["fields"] if draft["enabled"].get(f.id, True)]
    unc = uncertain_ids(enabled_fields)
    if is_pdf:
        g1, g2 = st.columns([1, 1])
        show_grid = g1.toggle("顯示重建出的表格格線", value=False,
                              help="藍線為系統重建的表格格線，可判斷問題出在表格重建還是欄位判斷")
        zoom = g2.slider("縮放（%）", 50, 300, 100, step=10, key="pv_zoom",
                         help="100% 為符合預覽框寬度；放大後可在框內上下左右捲動")
        images = render_pdf_pages(doc, enabled_fields, draft["source"], unc, show_grid, highlight,
                                  resolution=150 if zoom > 100 else None)
        if images:
            if len(images) > 1:
                page = st.select_slider("頁面", options=list(range(1, len(images) + 1)), value=1,
                                        key="preview_page")
            else:
                page = 1
            st.html(scroll_box(images[page - 1], pv_height, zoom))
        st.caption("🟩 已偵測欄位　🟧 型別不確定　🟥 新增欄位的框選範圍")
    else:
        st.html(scroll_box(render_html(doc, enabled_fields, unc), pv_height))
        st.caption("儲存格左上角為座標（表格-列-欄），手動新增欄位時依此選擇位置。綠底：已偵測；橘底：型別不確定。")
