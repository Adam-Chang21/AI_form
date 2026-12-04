"""頁面：欄位覆核（規格第 7 節）。左側範本預覽；右側左邊是欄位樹、右邊編輯選取的節點；可新增、搬移、刪除、儲存或放棄。"""
from __future__ import annotations

import streamlit as st

from aieip.app.common import (
    FORMAT_FROM_LABEL,
    FORMAT_LABELS,
    PAGE_LIST,
    PAGE_UPLOAD,
    TOP,
    TYPE_FROM_LABEL,
    TYPE_LABELS,
    add_node,
    count_fields,
    find,
    move,
    parent_choices,
    remove,
    schema_from_draft,
    split_options,
    uncertain_ids,
)
from aieip.app.preview import pdf_hotspots, render_html, render_pdf_pages, scroll_box
from aieip.core import store
from aieip.core.config import section
from aieip.core.detect import infer_anchor
from aieip.core.detect.locate import locate_label
from aieip.core.ir import Document, describe_path
from aieip.core.models import RULE_NAMES
from aieip.core.schema import Field, enabled_only, path_text, validate_schema, walk

DEBUG = bool(section("ui").get("debug", False))   # 除錯模式：顯示位置與偵測依據
TREE_PREFIX = "tree_"          # 欄位樹節點按鈕的元件 key 前綴（預覽的滑鼠對應用，見 preview.HOVER_JS）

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
fields: list[Field] = draft["fields"]
is_pdf = doc.source_format == "pdf"

st.title("🔍 欄位覆核")
mode = "編輯" if draft["form_id"] else "新增"
info = f"{mode}・原始檔：{draft['filename']}・偵測到 {count_fields(fields)} 個欄位"
if draft.get("elapsed") is not None:
    info += f"・解析＋偵測 {draft['elapsed']:.2f} 秒"
st.caption(info)

for w in doc.warnings:                       # 解析時的注意事項
    st.warning(w)
for e in st.session_state.pop("save_errors", []):
    st.error(e)

name = st.text_input("表單名稱", value=draft["name"], key=f"name_{draft['token']}")

# ---- 版面設定 ----
with st.expander("🖥️ 版面設定", expanded=False):
    v1, v2 = st.columns(2)
    layout = v1.radio("排列方式", ["左右並排", "上下排列"], horizontal=True, key="pv_layout",
                      help="範本較寬（例如 Excel 欄位很多）時，建議改為上下排列")
    ratio = v2.slider("預覽寬度（%）", 30, 70, 45, step=5, key="pv_ratio", disabled=layout != "左右並排")

# 欄位樹的層級：每一層往右縮排，左邊加一條該層顏色的直線（每個節點包在 key 為 lvl{層}_{id} 的容器裡）
LEVEL_COLORS = ["#4c78a8", "#54a24b", "#b279a2", "#f58518", "#72b7b2", "#9d755d"]
TREE_LEVEL_CSS = "\n".join(
    f'.st-key-tree_box [class*="st-key-lvl{d}_"] {{ margin-left: {d * 1.1:.1f}rem; '
    f'border-left: 3px solid {LEVEL_COLORS[(d - 1) % len(LEVEL_COLORS)]}; padding-left: .2rem; }}'
    for d in range(1, 13))

side = layout == "左右並排"
PANEL_H = "calc(100vh - 12rem)" if side else "calc(60vh)"
st.html(f"""<style>
[data-testid="stMainBlockContainer"] {{ padding: 3.5rem 1.5rem 1rem 1.5rem; max-width: none; }}
.st-key-tree_box {{ height: {PANEL_H}; overflow: auto; flex: 0 0 auto !important; }}
.st-key-tree_box [data-testid="stHorizontalBlock"], .st-key-tree_box .stHorizontalBlock {{ gap: 0 !important; }}
.st-key-tree_box button {{ min-height: 1.8rem; padding: 0 .3rem; justify-content: flex-start; text-align: left; }}
.st-key-tree_box button p {{ white-space: pre; }}
.st-key-tree_box button > div {{ justify-content: flex-start; }}
.st-key-tree_box {{ gap: 0; }}
{TREE_LEVEL_CSS}
[data-testid="stColumn"]:has(.st-key-preview_panel) {{ position: sticky; top: 3.75rem; align-self: flex-start; }}
</style>""")

if side:
    left, right = st.columns([ratio, 100 - ratio], gap="small")
else:
    left, right = st.container(), st.container()

ver = draft["ver"]


def _rerun(structure_changed: bool = True) -> None:
    if structure_changed:
        draft["ver"] += 1
    st.rerun()


def _node_label(f: Field, unc: set[str]) -> str:
    """縮排由外層容器的 CSS 處理（TREE_LEVEL_CSS）；有子節點的用粗體，並標出底下有幾項。"""
    fold = ("▸ " if f.id in draft["collapsed"] else "▾ ") if f.children else "　"
    text = f.label or "（無標籤）"
    if len(text) > 40:
        text = text[:39] + "…"
    kind = TYPE_LABELS.get(f.type, f.type)
    if f.children:
        kind += f"・{len(f.children)} 項"
    mark = "🟠" if f.id in unc else ""
    if not f.enabled:
        return f"{fold}:gray[~~{text}~~　{kind}・停用]"
    return f"{fold}{f'**{text}**' if f.children else text}{mark}　:gray[{kind}]"


# ================================================================ 右側：欄位樹＋選取節點的編輯區
with right:
    tree_col, edit_col = st.columns([5, 6], gap="small")
    unc = uncertain_ids(fields)

    # ---- 欄位樹 ----
    with tree_col:
        st.markdown("**欄位樹**　<small>點選節點編輯；滑鼠移到預覽中的欄位會標示對應的節點</small>",
                    unsafe_allow_html=True)
        with st.container(key="tree_box"):
            hidden: set[str] = set()
            for f, anc in walk(fields):
                if any(a.id in draft["collapsed"] or a.id in hidden for a in anc):
                    hidden.add(f.id)
                    continue
                if st.container(key=f"lvl{len(anc)}_{f.id}").button(
                        _node_label(f, unc), key=f"{TREE_PREFIX}{f.id}", width="stretch",
                        type="primary" if f.id == draft["selected"] else "tertiary"):
                    if f.id == draft["selected"] and f.children:        # 再點一次：展開／收合
                        draft["collapsed"] ^= {f.id}
                    draft["selected"] = f.id
                    st.rerun()
        t1 = t2 = st.container(horizontal=True)
        if t1.button("全部展開", width="stretch"):
            draft["collapsed"] = set()
            st.rerun()
        if t2.button("全部收合", width="stretch"):
            draft["collapsed"] = {f.id for f, _ in walk(fields) if f.children}
            st.rerun()
        st.caption("縮排與左邊的色線表示層級，粗體是底下還有欄位的節點。🟠 型別不確定。刪除線＝停用（儲存時不納入）。再點一次已選取的節點可展開／收合。")

    # ---- 選取節點的編輯區 ----
    with edit_col:
        hit = find(fields, draft["selected"])
        if hit is None:
            st.info("請從左邊的欄位樹選擇一個節點。")
            if st.button("➕ 新增欄位"):
                draft["selected"] = add_node(fields, None, False).id
                _rerun()
        else:
            node, anc = hit
            k = f"{node.id}_{ver}"
            st.markdown(f"**{path_text(anc, node)}**")
            node.enabled = st.toggle("啟用", value=node.enabled, key=f"en_{k}",
                                     help="關閉代表誤判；儲存時不納入（連同底下的節點）")
            node.label = st.text_input("標籤", value=node.label, key=f"lb_{k}",
                                       help="範本上的原文").strip()
            types = list(TYPE_LABELS.values())
            new_type = TYPE_FROM_LABEL[st.selectbox("型別", types, index=types.index(TYPE_LABELS[node.type]),
                                                    key=f"ty_{k}")]
            if new_type != node.type:
                node.type = new_type
            if not node.is_group:
                fmts = list(FORMAT_LABELS.values())
                node.format_hint = FORMAT_FROM_LABEL[st.selectbox(
                    "格式", fmts, index=fmts.index(FORMAT_LABELS.get(node.format_hint, "無")), key=f"fm_{k}")]
                if node.type == "choice":
                    node.options = split_options(st.text_input("選項", value="、".join(node.options),
                                                               key=f"op_{k}", help="以頓號或逗號分隔"))
                    node.multiple = st.checkbox("可複選", value=node.multiple, key=f"mu_{k}")
                else:
                    node.options, node.multiple = [], False
                node.required = st.checkbox("必填", value=node.required, key=f"rq_{k}")
            else:
                node.format_hint, node.options, node.multiple, node.required = None, [], False, False

            # 手動新增的欄位（規則漏偵測）：依標籤在範本上找到原文，自動推算填寫位置
            if node.detected_by == "manual" and not node.is_group and node.type != "detail_table":
                parent = anc[-1] if anc else None
                near = (parent.location.node if parent and parent.location else None) or \
                    (parent.label_node if parent else None)
                hits = locate_label(doc, node.label, node.type, near)
                if not hits:
                    node.location = None
                    st.warning(f"範本上找不到「{node.label}」。標籤要和範本上印的文字相同，系統才能找到填寫的位置。")
                else:
                    pick = 0
                    if len(hits) > 1:
                        pick = st.selectbox(f"範本上有 {len(hits)} 處「{node.label}」，請選擇是哪一處",
                                            range(len(hits)), format_func=lambda i: hits[i].context,
                                            key=f"hit_{k}_{node.label}_{node.type}")
                    else:
                        st.caption(f"已在範本上找到：{hits[0].context}")
                    node.location = hits[pick].location
                    node.anchor = infer_anchor(doc, node.location)

            # 上層（搬移）
            choices = parent_choices(fields, node.id)
            cur = anc[-1].id if anc else TOP
            keys = list(choices)
            new_parent = st.selectbox("上層", keys, index=keys.index(cur), format_func=lambda i: choices[i],
                                      key=f"pa_{k}", help="改變上層就會把這個節點（連同底下的節點）搬過去")
            if new_parent != cur and move(fields, node.id, new_parent):
                _rerun()

            # 位置與偵測依據：只在除錯模式顯示（config.toml 的 [ui] debug）
            if DEBUG:
                loc = node.location
                if loc is not None and loc.node:
                    where = describe_path(loc.node)
                elif loc is not None and loc.bbox is not None:
                    x0, top, x1, bottom = loc.bbox
                    where = f"第 {(loc.page or 0) + 1} 頁 區域 ({x0:.0f}, {top:.0f})–({x1:.0f}, {bottom:.0f})"
                else:
                    where = "（未指定）"
                st.caption(f"位置：{where}　｜　偵測依據：{RULE_NAMES.get(node.detected_by, node.detected_by)}")
            if node.note:
                st.caption(f"備註：{node.note}")
            if node.type == "detail_table" and node.blank_rows:
                st.caption(f"範本中的空白列數：{node.blank_rows}")

            # ---- 新增／刪除 ----
            b1 = b2 = b3 = st.container(horizontal=True)
            if b1.button("➕ 子節點", help="在這個節點底下新增一個欄位"):
                draft["selected"] = add_node(fields, node.id, True).id
                draft["collapsed"].discard(node.id)
                _rerun()
            if b2.button("➕ 同層節點", help="在這個節點之後新增一個欄位"):
                draft["selected"] = add_node(fields, node.id, False).id
                _rerun()
            if b3.button("🗑️ 刪除", help="刪除這個節點（連同底下的節點）"):
                parent = remove(fields, node.id)
                draft["selected"] = parent.id if parent else (fields[0].id if fields else None)
                _rerun()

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
            st.session_state["flash"] = f"已儲存「{schema.name}」（{count_fields(schema.fields)} 個欄位）"
            st.switch_page(PAGE_LIST)
        if s2.button("放棄"):
            st.session_state.pop("draft", None)
            st.session_state["flash"] = "已放棄，未寫入任何資料"
            st.switch_page(PAGE_LIST)

# ================================================================ 左側：範本預覽
with left, st.container(key="preview_panel"):
    shown = enabled_only(fields)
    unc_shown = uncertain_ids(shown)
    g1, g2, g3 = st.columns([2, 2, 3], vertical_alignment="center")
    g1.markdown("**範本預覽**")
    if is_pdf:
        show_grid = g2.toggle("表格格線", value=False,
                              help="藍線為系統重建的表格格線，可判斷問題出在表格重建還是欄位判斷")
        zoom = g3.slider("縮放（%）", 50, 300, 100, step=10, key="pv_zoom", label_visibility="collapsed",
                         help="縮放：100% 為符合預覽框寬度；放大後可在框內上下左右捲動")
        images = render_pdf_pages(doc, shown, draft["source"], unc_shown, show_grid, None,
                                  resolution=150 if zoom > 100 else None)
        page = 1
        if len(images) > 1:
            page = st.select_slider("頁面", options=list(range(1, len(images) + 1)), value=1,
                                    key="preview_page", label_visibility="collapsed")
        if images:
            box_h = PANEL_H.replace("12rem", "14.5rem") if len(images) > 1 else PANEL_H
            st.html(scroll_box(images[page - 1], box_h, zoom, hotspots=pdf_hotspots(doc, shown, page - 1),
                               tree_prefix=TREE_PREFIX), unsafe_allow_javascript=True)
        st.caption("🟩 已偵測　🟧 型別不確定。點預覽中的欄位可選取樹上的節點。")
    else:
        fit = g2.toggle("符合寬度", value=True, key="pv_fit", help="把整張範本縮到預覽框的寬度")
        zoom = g3.slider("縮放（%）", 50, 200, 100, step=10, key="pv_zoom_html", disabled=fit,
                         label_visibility="collapsed", help="縮放（關閉「符合寬度」時使用）")
        st.html(scroll_box(render_html(doc, shown, unc_shown), PANEL_H, zoom, fit=fit, tree_prefix=TREE_PREFIX),
                unsafe_allow_javascript=True)
        st.caption("綠底：已偵測；橘底：型別不確定。格子左上角是路徑（表格/列/欄）。點預覽中的欄位可選取樹上的節點。")

