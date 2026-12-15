"""成果物の出力: 設備図DXF / プレビューPNG / 設計計算書(Markdown)。"""
from __future__ import annotations
import math

from . import rules, sizing
from .engine import Result

# 系統ごとの作図オフセット（同一経路の重なり回避）[mm]
LANE = {"CW": (0, 0), "HW": (120, 120), "D": (-120, -120), "V": (-240, -240), "DR": (240, 240),
        "SP": (60, -60), "R": (0, 0), "OA": (0, 0), "EA": (0, 0)}
DRAWING_GROUPS = {
    "衛生": ["CW", "HW", "D", "V"],
    "空調": ["R", "DR"],
    "換気": ["OA", "EA"],
    "消防": ["SP"],
}


def _off(p, s):
    dx, dy = LANE.get(s, (0, 0))
    return (p[0] + dx, p[1] + dy)


def write_dxf(res: Result, out_path: str, systems=None):
    import ezdxf
    systems = systems or list(rules.SYSTEMS)
    if res.plan.source_type == "dxf":
        doc = ezdxf.readfile(res.plan.source_path)
        msp = doc.modelspace()
        # 建築図は薄く表示（色8）
        for e in msp:
            try:
                e.dxf.color = 8
            except Exception:
                pass
    else:
        doc = ezdxf.new("R2018", setup=True)
        msp = doc.modelspace()
        doc.layers.add("A-建築", color=8)
        for ls in res.plan.raw_lines:
            msp.add_line(ls.coords[0], ls.coords[1], dxfattribs={"layer": "A-建築"})
    doc.header["$INSUNITS"] = 4
    doc.header["$LTSCALE"] = 100
    if "JP" not in doc.styles:
        doc.styles.add("JP", font="msgothic.ttc")
    for lt in ("DASHED", "DASHDOT"):
        if lt not in doc.linetypes:
            ezdxf.setup_linetypes(doc)
            break
    for k, (name, layer, color, lt) in rules.SYSTEMS.items():
        if layer not in doc.layers:
            doc.layers.add(layer, color=color, linetype=lt)
        if layer + "-文字" not in doc.layers:
            doc.layers.add(layer + "-文字", color=color)
    doc.layers.add("M-機器", color=2) if "M-機器" not in doc.layers else None
    doc.layers.add("M-室情報", color=7) if "M-室情報" not in doc.layers else None
    txt = {"style": "JP", "height": 200}

    for s, routes in res.routes.items():
        if s not in systems:
            continue
        layer = rules.SYSTEMS[s][1]
        for rt in routes:
            for a, b, lab in rt.segments:
                a2, b2 = _off(a, s), _off(b, s)
                msp.add_line(a2, b2, dxfattribs={"layer": layer})
                if math.dist(a, b) >= 1500:
                    mx, my = (a2[0] + b2[0]) / 2, (a2[1] + b2[1]) / 2
                    ang = 90 if abs(a[0] - b[0]) < 1 else 0
                    msp.add_text(lab, dxfattribs={**txt, "layer": layer + "-文字", "rotation": ang,
                                                  "height": 150}).set_placement((mx + 60, my + 60))
            # 末端記号
            for t in rt.terminals:
                p = _off((t.x, t.y), s) if s in ("CW", "HW", "D", "V", "DR") else (t.x, t.y)
                if s == "SP":
                    msp.add_circle(p, 150, dxfattribs={"layer": layer})
                    msp.add_line((p[0] - 150, p[1]), (p[0] + 150, p[1]), dxfattribs={"layer": layer})
                elif s in ("OA", "EA"):
                    msp.add_lwpolyline([(p[0] - 225, p[1] - 225), (p[0] + 225, p[1] - 225),
                                        (p[0] + 225, p[1] + 225), (p[0] - 225, p[1] + 225)],
                                       close=True, dxfattribs={"layer": layer})
                    if s == "OA":
                        msp.add_circle(p, 150, dxfattribs={"layer": layer})
                    else:
                        msp.add_line((p[0] - 225, p[1] - 225), (p[0] + 225, p[1] + 225), dxfattribs={"layer": layer})
                    msp.add_text(f"{t.label} {t.load:.0f}m3/h", dxfattribs={**txt, "layer": layer + "-文字", "height": 120}
                                 ).set_placement((p[0] + 260, p[1] - 260))
                else:
                    msp.add_circle(p, 60, dxfattribs={"layer": layer})

    # 室内機
    if "R" in systems:
        for d in res.designs:
            for (x, y, kw) in d.indoor_units:
                msp.add_lwpolyline([(x - 420, y - 420), (x + 420, y - 420), (x + 420, y + 420), (x - 420, y + 420)],
                                   close=True, dxfattribs={"layer": "M-機器"})
                msp.add_text(f"AC {kw}kW", dxfattribs={**txt, "layer": "M-機器", "height": 150}).set_placement((x - 380, y - 380))
    # 起点（立管・屋外機）
    for p, syss in res.sources.items():
        if p is None:
            continue
        name = "屋外機" if syss == ["屋外機"] else "立管(" + "/".join(syss) + ")"
        msp.add_circle(p, 250, dxfattribs={"layer": "M-機器"})
        msp.add_text(name, dxfattribs={**txt, "layer": "M-機器", "height": 180}).set_placement((p[0] + 300, p[1] + 300))
    # 室情報
    for d in res.designs:
        c = d.room.poly.representative_point()
        lines = [f"{d.room.name or '?'} {d.room.area_m2:.1f}m2"]
        if d.vent_req_m3h:
            lines.append(f"必要換気 {d.vent_req_m3h:.0f}m3/h")
        if d.cooling_kw:
            lines.append(f"冷房 {d.cooling_kw:.1f}kW")
        msp.add_mtext("\\P".join(lines), dxfattribs={"layer": "M-室情報", "char_height": 150, "style": "JP"}
                      ).set_location((c.x, c.y - 400))
    doc.saveas(out_path)


def write_png(res: Result, out_path: str, systems=None, title=""):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    for f in ("IPAGothic", "IPAPGothic", "Noto Sans CJK JP"):
        if any(f == x.name for x in font_manager.fontManager.ttflist):
            plt.rcParams["font.family"] = f
            break
    systems = systems or list(rules.SYSTEMS)
    color = {"CW": "#1f77b4", "HW": "#d62728", "D": "#2ca02c", "V": "#7f7f7f", "R": "#9467bd",
             "DR": "#17becf", "OA": "#1f9bcf", "EA": "#ff7f0e", "SP": "#e377c2"}
    fig, ax = plt.subplots(figsize=(16, 11))
    lines = res.plan.raw_lines or res.plan.walls
    for w in lines:
        x, y = w.xy
        ax.plot(x, y, color="#bbbbbb", lw=0.6)
    for d in res.designs:
        c = d.room.poly.representative_point()
        ax.text(c.x, c.y, f"{d.room.name}\n{d.room.area_m2:.1f}m²", fontsize=6, ha="center", color="#444")
        for (x, y, kw) in d.indoor_units:
            if "R" in systems:
                ax.add_patch(plt.Rectangle((x - 420, y - 420), 840, 840, fill=False, ec=color["R"], lw=1))
    for s, routes in res.routes.items():
        if s not in systems:
            continue
        lw = 2.2 if s in ("OA", "EA") else 1.2
        ls = "--" if rules.SYSTEMS[s][3] == "DASHED" else "-." if rules.SYSTEMS[s][3] == "DASHDOT" else "-"
        for rt in routes:
            for a, b, lab in rt.segments:
                a2, b2 = _off(a, s), _off(b, s)
                ax.plot([a2[0], b2[0]], [a2[1], b2[1]], color=color[s], lw=lw, ls=ls)
                if math.dist(a, b) >= 2000:
                    ax.text((a2[0] + b2[0]) / 2, (a2[1] + b2[1]) / 2, lab, fontsize=5, color=color[s],
                            rotation=90 if abs(a[0] - b[0]) < 1 else 0)
            for t in rt.terminals:
                mk = {"SP": "o", "OA": "s", "EA": "x"}.get(s, ".")
                ax.plot(t.x, t.y, marker=mk, color=color[s], ms=4, mfc="none")
    for p, syss in res.sources.items():
        name = "屋外機" if syss == ["屋外機"] else "立管(" + "/".join(syss) + ")"
        if p:
            ax.plot(*p, marker="*", color="k", ms=10)
            ax.text(p[0] + 300, p[1] + 300, name, fontsize=6)
    handles = [plt.Line2D([], [], color=color[s], label=f"{s} {rules.SYSTEMS[s][0]}") for s in systems if s in res.routes]
    ax.legend(handles=handles, loc="upper right", fontsize=7)
    ax.set_aspect("equal")
    ax.set_title(title)
    ax.axis("off")
    fig.tight_layout()
    fig.savefig(out_path, dpi=160)
    plt.close(fig)


def write_report(res: Result, out_path: str, opt):
    L = ["# 設備自動作図 設計計算書（概略）", "",
         f"- 入力図面: `{res.plan.source_path}`",
         f"- 構造区分: {opt.building} / スプリンクラー作図: {'あり' if opt.sprinkler else 'なし'} / 天井高 {opt.ceiling_h}m",
         "", "> 本書は自動作図の根拠を示す概略計算です。実施設計では熱負荷計算・水理計算・所轄行政庁/消防との協議を行ってください。", "",
         "## 1. 室一覧と換気量（建築基準法施行令20条の2・20条の3・20条の8）", "",
         "| 室名 | 用途 | 面積m² | 必要換気量 m³/h | 根拠 | 排気量 m³/h | 根拠 |",
         "|---|---|---|---|---|---|---|"]
    for d in res.designs:
        r = d.room
        L.append(f"| {r.name or '-'} | {r.use} | {r.area_m2:.1f} | {d.vent_req_m3h:.0f} | {d.vent_basis or '-'} | "
                 f"{d.exhaust_m3h:.0f} | {d.exhaust_basis or '-'} |")
    L += ["", "## 2. 空調（ビル用マルチ, 概算原単位）", "", "| 室名 | 面積m² | 冷房負荷kW | 室内機 |", "|---|---|---|---|"]
    for d in res.designs:
        if d.indoor_units:
            L.append(f"| {d.room.name} | {d.room.area_m2:.1f} | {d.cooling_kw:.1f} | "
                     f"{len(d.indoor_units)}台 × {d.indoor_units[0][2]}kW |")
    tot = sum(d.cooling_kw for d in res.designs)
    L += ["", f"冷房負荷合計 {tot:.1f} kW（屋外機選定は同時使用率・能力補正を考慮して別途）", ""]
    L += ["## 3. 衛生器具と負荷単位（SHASE-S206）", "", "| 室名 | 器具 | 給水FU | 排水DFU |", "|---|---|---|---|"]
    fu_t = dfu_t = 0
    for d in res.designs:
        for f in d.room.fixtures:
            name, fu, dfu, *_ = rules.FIXTURES[f.kind]
            fu_t += fu
            dfu_t += dfu
            L.append(f"| {d.room.name} | {name} | {fu} | {dfu} |")
    fv = any(f.kind == "wc_fv" for d in res.designs for f in d.room.fixtures)
    a, q = sizing.water_size(fu_t, fv) if fu_t else (0, 0)
    da, sl = sizing.drain_size(dfu_t) if dfu_t else (0, "")
    L += ["", f"合計 給水 {fu_t} FU → 同時使用流量 {q:.0f} L/min → 給水主管 {a}A（流速 {rules.WATER_V_MAX} m/s 以下）",
          f"合計 排水 {dfu_t} DFU → 排水横主管 {da}A 勾配 {sl}", ""]
    L += ["## 4. スプリンクラー（消防法施行規則13条の2）", "",
          f"水平距離 r = {rules.SP_RADIUS[opt.building]} m の円で天井全域を包含するよう配置（正方形配置 間隔 r√2）", "",
          "| 室名 | ヘッド数 |", "|---|---|"]
    for d in res.designs:
        if d.sp_heads:
            L.append(f"| {d.room.name} | {d.sp_heads} |")
    L += ["", f"合計 {sum(d.sp_heads for d in res.designs)} 個", ""]
    L += ["## 5. 確認事項・警告", ""] + [f"- {w}" for w in res.warnings] + [""]
    L += ["## 6. 採用基準値の出典", "",
          "- 換気: 建築基準法施行令 第20条の2, 第20条の3, 第20条の8 / 昭45建告1826（冷凍空調手帳 8章で式を確認）",
          "- 器具給水・排水負荷単位、排水管径、勾配: SHASE-S206（空調・衛生技術データブック 図表N-2〜N-4 / 給排水・衛生設備計画設計の実務の知識 表2・32）",
          "- スプリンクラー: 消防法施行令12条, 同施行規則13条〜13条の6（給排水・衛生設備計画設計の実務の知識 7章）",
          "- ★印の値（rules.py）は参考PDFのOCRで表の数値が判読できず一般値を採用。要確認。"]
    open(out_path, "w", encoding="utf-8").write("\n".join(L))
