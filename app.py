"""建物条件の入力画面（ブラウザで操作）

起動:  streamlit run app.py
"""
import io
import json
import os
import tempfile
import zipfile
from dataclasses import asdict

import pandas as pd
import streamlit as st

from setsubi_draw import engine, output
from setsubi_draw.conditions import BuildingConditions, FloorInfo, FIRE_USES

st.set_page_config(page_title="設備自動作図", layout="wide")
st.title("設備自動作図 ― 建物条件の入力")
st.caption("建築平面図（DXF / ベクターPDF）と建物条件から、必要設備を判定し、配管・ダクトを自動作図します。")

# ------------------------------------------------------------ 条件ファイルの読込
with st.sidebar:
    st.header("条件ファイル")
    up = st.file_uploader("保存済みの建物条件（JSON）を読み込む", type=["json"])
    base = BuildingConditions()
    if up:
        d = json.load(up)
        floors = d.pop("floors", [])
        if d.get("outdoor_unit_xy"):
            d["outdoor_unit_xy"] = tuple(d["outdoor_unit_xy"])
        base = BuildingConditions(**d)
        st.success("読み込みました（平面図は改めてアップロードしてください）")

# ------------------------------------------------------------ 1. 平面図
st.header("1. 各階の平面図")
files = st.file_uploader("平面図（JWW・DXF・ベクターPDF）。複数階をまとめて選択できます（階の位置は通り芯で自動合わせ）",
                         type=["jww", "dxf", "pdf"],
                         accept_multiple_files=True)
c1, c2 = st.columns(2)
scale = c1.number_input("PDFの縮尺（1/○○ の分母。A3縮小版なら A1縮尺の2倍）", value=100, step=50)
pdf_page = c2.number_input("PDFの平面図のページ番号（1始まり）", value=1, step=1)
spec_file = st.file_uploader("特記仕様書（PDF・任意）: ●印の設備工事・延床面積・構造を自動で読み取ります", type=["pdf"])
spec_pages = st.text_input("特記仕様書のページ（例: 1 または 1,2）", value="1")
law_file = st.file_uploader("法規チェックリスト（JWW/DXF・任意）: 排煙・換気の方針を読み取ります", type=["jww", "dxf"])
finish_file = st.file_uploader("内部仕上表（JWW/DXF/PDF・任意）: 室ごとの天井高・直天・備考（集水桝等）を読み取ります",
                               type=["jww", "dxf", "pdf"])
kitchen_files = st.file_uploader("厨房機器の給排水設備図（PDF・任意・複数可）: 接続点を読み取り、平面図に自動で位置合わせして配管します",
                                 type=["pdf"], accept_multiple_files=True)
kitchen_rows = []
for i, f in enumerate(kitchen_files or []):
    c1, c2, c3, c4 = st.columns([3, 2, 1, 1])
    c1.write(f"**{f.name}**")
    room = c2.text_input("平面図上の室名（例: 惣菜作業室）", key=f"kr{i}")
    kpage = c3.number_input("ページ（0=自動）", value=0, step=1, key=f"kp{i}")
    kscale = c4.number_input("縮尺 1/", value=50, step=10, key=f"ks{i}")
    kitchen_rows.append((f, room, int(kpage), float(kscale)))
floors = []
if files:
    st.write("各ファイルの階を指定してください（地下は B1 → 階 -1）")
    for i, f in enumerate(files):
        c1, c2, c3, c4, c5 = st.columns([3, 1, 1, 1, 1])
        c1.write(f"**{f.name}**")
        name = c2.text_input("階名", value=f"{i+1}F", key=f"n{i}")
        level = c3.number_input("階", value=i + 1, step=1, key=f"l{i}")
        fh = c4.number_input("階高 m", value=4.0, step=0.1, key=f"h{i}")
        wl = c5.checkbox("無窓階", key=f"w{i}")
        floors.append((f, FloorInfo(name=name, level=int(level), floor_height=fh, windowless=wl)))

# ------------------------------------------------------------ 2. 建物条件
st.header("2. 建物条件")
uses = list(FIRE_USES)
c1, c2, c3 = st.columns(3)
fire_use = c1.selectbox("用途（消防法施行令 別表第一）", uses, index=uses.index(base.fire_use),
                        format_func=lambda k: f"({k}) {FIRE_USES[k]}")
total_area = c2.number_input("延べ面積 m²（0 なら平面図から推定）", value=float(base.total_area), step=100.0)
structure = c3.selectbox("構造", ["fireproof", "quasi", "other"],
                         index=["fireproof", "quasi", "other"].index(base.structure),
                         format_func={"fireproof": "耐火建築物", "quasi": "準耐火建築物", "other": "その他"}.get)
c1, c2, c3 = st.columns(3)
floors_above = c1.number_input("地上階数", value=max(base.floors_above, len(floors) or 1), step=1)
floors_below = c2.number_input("地下階数", value=base.floors_below, step=1)
height = c3.number_input("建物高さ m", value=float(base.height_m), step=1.0)
c1, c2, c3 = st.columns(3)
interior = c1.checkbox("内装を難燃材料以上で仕上げ", value=base.interior_finish)
hs = c2.checkbox("スプリンクラーに高感度型ヘッドを使う（r=2.6m）", value=base.hs_sprinkler)
smoke_nat = c3.checkbox("自然排煙が可能（開放できる窓 ≧ 床面積の1/50）", value=base.smoke_natural)

st.subheader("断面（天井内の納まり）")
c1, c2, c3 = st.columns(3)
ceiling = c1.number_input("天井高 m", value=base.ceiling_h, step=0.1)
slab = c2.number_input("スラブ厚 m", value=base.slab_t, step=0.01)
beam = c3.number_input("大梁せい m", value=base.beam_depth, step=0.05)

st.subheader("設備条件")
c1, c2, c3 = st.columns(3)
kitchen_kw = c1.number_input("厨房の火気使用量 kW（厨房がある場合）", value=base.kitchen_kw, step=5.0)
hood = c2.selectbox("厨房の排気フード", [40, 30, 20], index=[40, 30, 20].index(base.hood_coef),
                    format_func={40: "フードなし（40KQ）", 30: "フードI型（30KQ）", 20: "フードII型（20KQ）"}.get)
hot = c3.selectbox("給湯", ["auto", "central", "local", "none"], index=["auto", "central", "local", "none"].index(base.hot_water),
                   format_func={"auto": "器具から自動判定", "central": "中央式", "local": "局所式", "none": "なし"}.get)
c1, c2 = st.columns(2)
ou = c1.text_input("屋外機の位置 x,y [mm]（空欄なら外壁上に自動配置）",
                   value=",".join(f"{v:.0f}" for v in base.outdoor_unit_xy) if base.outdoor_unit_xy else "")

st.subheader("追加ルール（条例・行政指導・施主標準・令32条特例）")
st.caption("法令の一般規定と違う扱いをする場合に追加します。例: SP / 必要 / ○○市火災予防条例第○条")
rules_df = st.data_editor(
    pd.DataFrame(base.local_rules or [], columns=["key", "required", "basis", "scope_uses", "aux_hydrant"]),
    num_rows="dynamic", column_config={
        "key": st.column_config.SelectboxColumn("設備", options=["SP", "FH", "SE", "HW", "AC", "VENT"]),
        "required": st.column_config.CheckboxColumn("必要"),
        "basis": st.column_config.TextColumn("根拠（条例名・条文・協議記録など）", width="large"),
        "scope_uses": st.column_config.TextColumn("SPヘッドの設置範囲（室用途。空欄=全域。例: workroom,kitchen,rest,office,storage）"),
        "aux_hydrant": st.column_config.CheckboxColumn("範囲外に補助散水栓")},
    key="rules")
local_rules = []
for r in rules_df.to_dict("records"):
    if not r.get("key"):
        continue
    d = dict(key=r["key"], required=bool(r["required"]), basis=r["basis"] or "")
    if r.get("scope_uses"):
        d["scope_uses"] = r["scope_uses"]
    if r.get("aux_hydrant"):
        d["aux_hydrant"] = True
    local_rules.append(d)

st.subheader("判定の上書き（通常は「自動」のまま）")
force = {}
cols = st.columns(4)
for col, (k, label) in zip(cols, [("SP", "スプリンクラー"), ("FH", "屋内消火栓"), ("SE", "機械排煙"), ("HW", "給湯")]):
    v = col.radio(label, ["自動", "必要", "不要"], horizontal=True, key=f"f{k}",
                  index={None: 0, True: 1, False: 2}[base.force.get(k)])
    if v != "自動":
        force[k] = v == "必要"

cond = BuildingConditions(
    fire_use=fire_use, total_area=total_area, floors_above=int(floors_above), floors_below=int(floors_below),
    height_m=height, structure=structure, interior_finish=interior, hs_sprinkler=hs, ceiling_h=ceiling,
    slab_t=slab, beam_depth=beam, smoke_natural=smoke_nat, kitchen_kw=kitchen_kw, hood_coef=hood,
    hot_water=hot, force=force, local_rules=local_rules,
    outdoor_unit_xy=tuple(float(v) for v in ou.split(",")) if ou.strip() else None,
    floors=[fi for _, fi in floors] or [FloorInfo()],
)
with st.sidebar:
    st.download_button("この建物条件を保存（JSON）",
                       json.dumps(asdict(cond), ensure_ascii=False, indent=2).encode("utf-8"),
                       file_name="建物条件.json", mime="application/json")

# ------------------------------------------------------------ 3. 実行
st.header("3. 自動作図")
if st.button("自動作図を実行", type="primary", disabled=not floors):
    work = tempfile.mkdtemp()
    for f, fi in floors:
        p = os.path.join(work, f.name)
        with open(p, "wb") as w:
            w.write(f.getbuffer())
        fi.path = p
    if spec_file:
        sp = os.path.join(work, "spec_" + spec_file.name)
        with open(sp, "wb") as w:
            w.write(spec_file.getbuffer())
        cond.spec_pdf = sp
        cond.spec_pages = [int(x) for x in spec_pages.replace("，", ",").split(",") if x.strip().isdigit()]
    if law_file:
        lp = os.path.join(work, "law_" + law_file.name)
        with open(lp, "wb") as w:
            w.write(law_file.getbuffer())
        cond.law_checklist = lp
    if finish_file:
        fp = os.path.join(work, "finish_" + finish_file.name)
        with open(fp, "wb") as w:
            w.write(finish_file.getbuffer())
        cond.finish_table = fp
    for f, room, kpage, kscale in kitchen_rows:
        kp = os.path.join(work, "kitchen_" + f.name)
        with open(kp, "wb") as w:
            w.write(f.getbuffer())
        cond.kitchen_sheets.append(dict(path=kp, room=room, scale=kscale, **({"page": kpage} if kpage else {})))
    with st.spinner("室の認識・設備判定・ルーティング中..."):
        try:
            B = engine.run_building(cond, scale=scale, page=int(pdf_page) - 1, res=400 if scale >= 300 else 200)
            out_dir = os.path.join(work, "out")
            paths = output.export_all(B, out_dir)
        except Exception as e:
            st.error(f"処理できませんでした: {e}")
            st.stop()
    st.session_state["result"] = (B, paths)

if "result" in st.session_state:
    B, paths = st.session_state["result"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in paths:
            z.write(p, os.path.basename(p))
    st.download_button("成果物をまとめてダウンロード（DXF・PNG・計算書）", buf.getvalue(), "設備自動作図.zip",
                       type="primary")
    if B.spec:
        st.subheader("特記仕様書からの読取り")
        st.write(B.spec.info)
        st.dataframe(pd.DataFrame([{"設備": k, "●": "●" if v else "", "読み取った行": B.spec.evidence.get(k, "")[:60]}
                                   for k, v in B.spec.flags.items()]), hide_index=True)
    if B.risers:
        st.subheader("立管サイズ（系統図）")
        st.dataframe(pd.DataFrame(B.risers).fillna(""), hide_index=True)
    for r in B.floors:
        st.subheader(f"{r.floor.name}")
        st.dataframe(pd.DataFrame([{"設備": j.name, "判定": "必要" if j.required else "不要", "根拠": j.basis}
                                   for j in r.judgements.values()]), hide_index=True, width="stretch")
        groups = [g for g, sy in output.DRAWING_GROUPS.items() if any(x in r.routes for x in sy)]
        imgs = {os.path.basename(p): p for p in paths if p.endswith(".png")}
        for tab, g in zip(st.tabs(["設備全体"] + groups), ["設備全体"] + groups):
            with tab:
                key = f"{r.floor.name}_{g}.png"
                if key in imgs:
                    st.image(imgs[key])
        if r.penetrations:
            st.write(f"区画貫通 {len(r.penetrations)} 箇所 / 納まり要検討 {len(r.section)} 箇所")
        if r.warnings:
            with st.expander(f"確認事項 {len(r.warnings)} 件"):
                for w in r.warnings:
                    st.write("・" + w)
    with st.expander("設計計算書（全文）"):
        st.markdown(open(next(p for p in paths if p.endswith(".md")), encoding="utf-8").read())
