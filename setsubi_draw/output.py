"""成果物の出力: 設備図DXF / プレビューPNG / 設計計算書(Markdown)。"""
from __future__ import annotations
import os
import math
import re
from collections import Counter

from . import modes, owner_std, rules, sizing
from .engine import Result

# 系統ごとの作図オフセット（同一経路の重なり回避）[mm]
LANE = {"CW": (0, 0), "HW": (120, 120), "D": (-120, -120), "V": (-240, -240), "DR": (240, 240),
        "SP": (60, -60), "FH": (-60, 60), "RD": (0, 0), "R": (0, 0), "OA": (0, 0), "EA": (0, 0), "SE": (0, 0), "SA": (0, 0), "RA": (0, 0)}
DRAWING_GROUPS = {
    "衛生": ["CW", "HW", "D", "V", "RD"],
    "空調": ["R", "DR"],
    "換気": ["OA", "EA", "SA", "RA"],
    "排煙": ["SE"],
    "消防": ["SP", "FH"],
}


_NOT_RISER = ("T5A", "SPヘッド", "水栓", "融雪", "送水口", "EA EF", "送風機", "DT-1", "DT-2", "パス", "屋外", "桝", "外壁", "阻集器", "量水器", "引込み", "配置図", "ファン", "消火器", "ポンプ", "雨水", "竪樋", "水抜栓", "圧送",
              "換気扇", "壁付", "通気口", "ドレン放流", "EH ", "送水口", "消火装置", "電気ヒーター", "バルブボックス", "下水道本管", "デシカント", "冷凍機")


def _off(p, s):
    dx, dy = LANE.get(s, (0, 0))
    return (p[0] + dx, p[1] + dy)


def _src_visible(syss, systems):
    """系統を絞った図面（例: 消防）に、関係しない起点（屋外桝・給水引込み等）を出さない。"""
    if not systems:
        return True
    t = "/".join(syss)
    tags = {"D": ("桝", "DT-1", "DT-2", "外壁貫通", "阻集器", "汚水ポンプ", "圧送", "下水道", "PD-1", "ポンプ槽", "浄化槽", "浸透槽"), "RD": ("雨水", "竪樋"), "CW": ("給水", "受水槽", "EH ", "量水器", "水抜栓"), "HW": ("給湯",),
            "V": ("通気",), "DR": ("DR", "ドレン"), "SP": ("SP", "消火", "スプリンクラー", "送水口", "逆止弁"),
            "FH": ("FH", "消火"), "R": ("屋外機", "冷媒", "電気ヒーター"), "EA": ("EA", "簡易自動消火", "FE 送風機"), "OA": ("OA", "パス", "エアー搬送"), "SA": ("デシカント",), "SE": ("排煙",), "CW_": ()}
    return any(any(k in t for k in tags.get(s, (s,))) for s in systems)


def write_dxf(res: Result, out_path: str, systems=None):
    import ezdxf
    full_base = systems is None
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
    elif res.plan.source_type == "jww" and full_base:
        # 元のJWW図面（全レイヤ）を下図として灰色で取り込み、その上に設備レイヤを追加する
        from . import jww_reader as jr
        off = getattr(res.floor, "offset", None) or (0.0, 0.0)
        doc = jr.build_dxf(jr.read(res.plan.source_path), off[0], off[1], color=8)
        msp = doc.modelspace()
    else:
        doc = _new_dxf()
        msp = doc.modelspace()
        doc.layers.add("A-建築", color=8)
        if res.plan.source_type == "jww":
            for ls in res.plan.walls:
                msp.add_line(ls.coords[0], ls.coords[1], dxfattribs={"layer": "A-建築"})
        for ls in res.plan.raw_lines:
            msp.add_line(ls.coords[0], ls.coords[1], dxfattribs={"layer": "A-建築"})
    doc.header["$INSUNITS"] = 4
    doc.header["$LTSCALE"] = 100
    if "JP" not in doc.styles:
        doc.styles.add("JP", font="msgothic.ttc")
    from . import symbols as SY
    for lt in ("DASHED", "DASHDOT", "DASHDOT2", "DOT"):
        if lt not in doc.linetypes:
            ezdxf.setup_linetypes(doc)
            break
    for k, (name, layer, color, lt) in rules.SYSTEMS.items():
        if k in SY.LINE_STYLE:      # 線の色・線種は設計図の凡例（機械-01）に合わせる
            color, lt = SY.LINE_STYLE[k][0], SY.LINE_STYLE[k][1]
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
                w = _duct_w(lab) if s in DUCTS else 0
                if w:
                    for p, q in _duct_outline(a2, b2, w):      # ダクトは実寸幅の2本線
                        msp.add_line(p, q, dxfattribs={"layer": layer})
                else:
                    msp.add_line(a2, b2, dxfattribs={"layer": layer})
                if math.dist(a, b) >= 1500:
                    mx, my = (a2[0] + b2[0]) / 2, (a2[1] + b2[1]) / 2
                    ang = 90 if abs(a[0] - b[0]) < 1 else 0
                    o = w / 2 + 60
                    msp.add_text(lab, dxfattribs={**txt, "layer": layer + "-文字", "rotation": ang,
                                                  "height": 150}).set_placement((mx + (o if ang else 60), my + (60 if ang else o)))
            # 末端記号
            for t in rt.terminals:
                p = _off((t.x, t.y), s) if s in ("CW", "HW", "D", "V", "DR") else (t.x, t.y)
                if t.radius:
                    # 包括円（有効範囲: SPヘッド r=2.3m等 / 補助散水栓 15m / 消火栓 25m・15m）
                    if "F-包括円" not in doc.layers:
                        doc.layers.add("F-包括円", color=6, linetype="DASHED")
                    msp.add_circle((t.x, t.y), t.radius, dxfattribs={"layer": "F-包括円"})
                if s == "SP" and t.label == "補助散水栓":
                    _emit_dxf(msp, SY.aux_hydrant(*p), layer)
                elif s == "SP":
                    _emit_dxf(msp, SY.sp_head(p[0], p[1], _sp_kind(res, t)), layer)
                elif s == "FH":
                    msp.add_lwpolyline([(p[0] - 400, p[1] - 150), (p[0] + 400, p[1] - 150), (p[0] + 400, p[1] + 150),
                                        (p[0] - 400, p[1] + 150)], close=True, dxfattribs={"layer": layer})
                    msp.add_text("消火栓", dxfattribs={**txt, "layer": layer + "-文字", "height": 120}).set_placement((p[0] + 450, p[1]))
                elif s == "SE":
                    msp.add_lwpolyline([(p[0] - 400, p[1] - 400), (p[0] + 400, p[1] - 400), (p[0] + 400, p[1] + 400),
                                        (p[0] - 400, p[1] + 400)], close=True, dxfattribs={"layer": layer})
                    msp.add_text(f"排煙口 {t.load:.0f}m3/min", dxfattribs={**txt, "layer": layer + "-文字", "height": 120}
                                 ).set_placement((p[0] + 450, p[1] - 450))
                elif s in ("OA", "EA"):
                    # 天井換気扇（四角にX）・給気（四角に円）と風量（機械-14）
                    _emit_dxf(msp, (SY.supply_fan if s == "OA" else SY.ceiling_fan)(p[0], p[1], t.load), layer)
                    if t.label:
                        msp.add_text(t.label, dxfattribs={**txt, "layer": layer + "-文字", "height": 120}
                                     ).set_placement((p[0] + 430, p[1] + 120))
                else:
                    msp.add_circle(p, 60, dxfattribs={"layer": layer})

    # 防火区画貫通・断面納まり
    if "M-区画貫通" not in doc.layers:
        doc.layers.add("M-区画貫通", color=1)
        doc.layers.add("M-納まり検討", color=7)
    for i, pe in enumerate(res.penetrations):
        if pe.system not in systems:
            continue
        x, y = pe.x, pe.y
        msp.add_lwpolyline([(x, y + 250), (x - 220, y - 130), (x + 220, y - 130)], close=True, dxfattribs={"layer": "M-区画貫通"})
        tag = "FD" if pe.system in ("EA", "OA") else "HFD" if pe.system == "SE" else "区"
        msp.add_text(tag, dxfattribs={**txt, "layer": "M-区画貫通", "height": 120}).set_placement((x + 250, y + 150))
    for si in res.section:
        if si.system not in systems:
            continue
        msp.add_circle((si.x, si.y), 300, dxfattribs={"layer": "M-納まり検討"})
        msp.add_text("要検討", dxfattribs={**txt, "layer": "M-納まり検討", "height": 120}).set_placement((si.x + 320, si.y - 320))
    if res.mode:                          # DXF だけを渡しても種類が分かるように、建物の上に書く
        if "M-図面の種類" not in doc.layers:
            doc.layers.add("M-図面の種類", color=1)
        bx = res.plan.outline.bounds
        msp.add_text(modes.note(res.mode), dxfattribs={**txt, "layer": "M-図面の種類", "height": 800}).set_placement((bx[0], bx[3] + 3000))
    for x, y, s, text in res.marks:
        if s not in systems:
            continue
        if "M-落としどころ" not in doc.layers:
            doc.layers.add("M-落としどころ", color=1)
        msp.add_lwpolyline([(x, y + 300), (x - 260, y - 150), (x + 260, y - 150)], close=True, dxfattribs={"layer": "M-落としどころ"})
        msp.add_text("▲ " + text, dxfattribs={**txt, "layer": "M-落としどころ", "height": 200}).set_placement((x + 350, y + 150))
    # 室内機
    if "R" in systems:
        for d in res.designs:
            for (x, y, kw) in d.indoor_units:
                _emit_dxf(msp, SY.indoor_unit(x, y, kw, d.ac_kind), "M-機器")
    # 起点（立管・屋外機）
    for p, syss in res.sources.items():
        if p is None or not _src_visible(syss, systems):
            continue
        name = "/".join(dict.fromkeys(syss)) if (syss in (["屋外機"], ["屋外桝"]) or all(any(k in x for k in _NOT_RISER) for x in syss)) \
            else "立管(" + "/".join(syss) + ")"
        sym = SY.for_source(p[0], p[1], syss)
        if sym is not None:
            _emit_dxf(msp, sym, "M-機器")
            if not any(k in name for k in ("消火器", "屋外桝", "竪樋")):
                msp.add_text(name, dxfattribs={**txt, "layer": "M-機器", "height": 150}).set_placement((p[0] + 600, p[1] - 500))
        else:
            _emit_dxf(msp, SY.riser(*p), "M-機器")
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
    # 凡例（設計図の凡例の形。図面の左外）
    if res.plan.outline is not None and not res.plan.outline.is_empty:
        bx0, by0, bx1, by1 = res.plan.outline.bounds
        try:      # 下図（建築図）の外側に置く: 図形全体の左端より左
            from ezdxf import bbox as _bb
            ext = _bb.extents(msp, fast=True)
            if ext.has_data:
                bx0, by1 = min(bx0, ext.extmin.x), max(by1, min(ext.extmax.y, by1 + 30000))
        except Exception:
            pass
        if "M-凡例" not in doc.layers:
            doc.layers.add("M-凡例", color=7)
        _emit_dxf(msp, SY.legend(bx0 - 19000, by1, [k for k in systems if k in res.routes]), "M-凡例")
    _save(doc, out_path)


def _emit_dxf(msp, prims, layer, style="JP", color=None):
    """symbols.py の部品を DXF に描く（塗りは SOLID ハッチ）。"""
    from . import symbols as SY
    att = {"layer": layer}
    if color is not None:
        att["color"] = color
    for pr in prims:
        k = pr[0]
        if k == "line":
            msp.add_line(pr[1], pr[2], dxfattribs=att)
        elif k == "circle":
            msp.add_circle(pr[1], pr[2], dxfattribs=att)
        elif k == "fill":
            h = msp.add_hatch(dxfattribs=att)
            h.paths.add_polyline_path(pr[1], is_closed=True)
        elif k == "text":
            t = msp.add_text(pr[2], dxfattribs={**att, "style": style, "height": pr[3]})
            if pr[4] == "c":
                from ezdxf.enums import TextEntityAlignment
                t.set_placement(pr[1], align=TextEntityAlignment.MIDDLE_CENTER)
            else:
                t.set_placement(pr[1])
        elif k == "pipe":
            st = SY.LINE_STYLE.get(pr[1])
            lay = rules.SYSTEMS[pr[1]][1]
            msp.add_line(pr[2], pr[3], dxfattribs={"layer": lay})
            if st and st[4]:
                mx = (pr[2][0] + pr[3][0]) / 2
                msp.add_text(st[4], dxfattribs={"layer": lay, "style": style, "height": 200}).set_placement((mx - 150, pr[2][1] + 80))


def _emit_mpl(ax, prims, color, lw=0.7):
    """symbols.py の部品を matplotlib に描く。"""
    import matplotlib.pyplot as plt
    from . import symbols as SY
    for pr in prims:
        k = pr[0]
        if k == "line":
            ax.plot([pr[1][0], pr[2][0]], [pr[1][1], pr[2][1]], color=color, lw=lw)
        elif k == "circle":
            ax.add_patch(plt.Circle(pr[1], pr[2], fill=False, ec=color, lw=lw))
        elif k == "fill":
            ax.add_patch(plt.Polygon(pr[1], closed=True, fc=color, ec=color, lw=0.3))
        elif k == "text":
            ax.text(pr[1][0], pr[1][1], pr[2], fontsize=max(3, pr[3] / 60), color=color,
                    ha="center" if pr[4] == "c" else "left", va="center" if pr[4] == "c" else "bottom")
        elif k == "pipe":
            st = SY.LINE_STYLE.get(pr[1])
            ax.plot([pr[2][0], pr[3][0]], [pr[2][1], pr[3][1]], color=st[2], ls=st[3], lw=1.2)
            if st[4]:
                ax.text((pr[2][0] + pr[3][0]) / 2, pr[2][1] + 120, st[4], fontsize=4, color=st[2], ha="center")


def _sp_kind(res, t):
    """SPヘッドの種類: 直天の室=上向、加熱調理のある作業室（惣菜）・厨房=96℃、その他=下向72℃（機械-08・09）。"""
    rm = _room_of(res, t)
    if rm is None:
        return "down"
    if rm.use == "kitchen" or "惣菜" in (rm.name or ""):
        return "hot"
    if getattr(rm, "direct_ceiling", False):
        return "up"
    return "down"


def _room_of(res, t):
    m = getattr(res, "_room_by_id", None)
    if m is None:
        m = {getattr(r, "id", i): r for i, r in enumerate(res.plan.rooms)}
        res._room_by_id = m
    return m.get(t.room_id)


def _new_dxf():
    from .jww_reader import new_dxf
    return new_dxf()


DUCTS = ("OA", "EA", "SE", "SA", "RA")


def _duct_w(lab: str) -> float:
    """ダクト表示（φ150 / 400x300）から幅 [mm]。"""
    m = re.search(r"φ(\d+)", lab)
    if m:
        return float(m.group(1))
    m = re.search(r"(\d+)x(\d+)", lab)
    return float(m.group(1)) if m else 0.0


def _duct_outline(a, b, w):
    """ダクト区間の2本線（実寸幅、継手部が重なるよう端を w/2 延ばす）。"""
    L = math.dist(a, b)
    if L < 1 or w <= 0:
        return []
    ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
    nx, ny = -uy * w / 2, ux * w / 2
    a0 = (a[0] - ux * w / 2, a[1] - uy * w / 2)
    b0 = (b[0] + ux * w / 2, b[1] + uy * w / 2)
    return [((a0[0] + nx, a0[1] + ny), (b0[0] + nx, b0[1] + ny)),
            ((a0[0] - nx, a0[1] - ny), (b0[0] - nx, b0[1] - ny))]


def _save(doc, out_path):
    """図形範囲（$EXTMIN/$EXTMAX）と初期表示を図面全体に合わせて保存する。
    （未設定だとCADビューアが原点付近を表示し、何も描かれていないように見える）"""
    from ezdxf import bbox, zoom
    msp = doc.modelspace()
    ext = bbox.extents(msp, fast=True)
    if ext.has_data:
        msp.dxf.extmin = ext.extmin      # ezdxf は保存時にレイアウトの範囲でヘッダを上書きする
        msp.dxf.extmax = ext.extmax
        doc.header["$EXTMIN"] = ext.extmin
        doc.header["$EXTMAX"] = ext.extmax
        doc.header["$LIMMIN"] = (ext.extmin.x, ext.extmin.y)
        doc.header["$LIMMAX"] = (ext.extmax.x, ext.extmax.y)
        # 初期表示は図形の大部分が入る範囲（離れた所にある孤立した文字などで縮小表示にならないように）
        import numpy as np
        pts = [(e.dxf.start.x, e.dxf.start.y) for e in msp.query("LINE")]
        if len(pts) > 50:
            a = np.array(pts)
            lo, hi = np.percentile(a, 0.5, axis=0), np.percentile(a, 99.5, axis=0)
            pad = 0.05 * (hi - lo)
            zoom.window(msp, tuple(lo - pad), tuple(hi + pad))
        else:
            zoom.extents(msp, factor=1.05)
    doc.saveas(out_path)


def write_png(res: Result, out_path: str, systems=None, title="", view=None):
    """view=(x0,y0,x1,y1) を渡すと、その範囲だけを拡大して描く。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    from matplotlib.patches import Circle
    for f in ("IPAGothic", "IPAPGothic", "Noto Sans CJK JP"):
        if any(f == x.name for x in font_manager.fontManager.ttflist):
            plt.rcParams["font.family"] = f
            break
    systems = systems or list(rules.SYSTEMS)
    from . import symbols as SY
    # 線の色・線種は設計図の凡例（機械-01）に合わせる（symbols.LINE_STYLE）
    color = {k: v[2] for k, v in SY.LINE_STYLE.items()}
    fig, ax = plt.subplots(figsize=(16, 11))
    lines = res.plan.raw_lines or res.plan.walls
    for w in lines:
        x, y = w.xy
        ax.plot(x, y, color="#bbbbbb", lw=0.6)
    for w in res.plan.beam_lines:
        x, y = w.xy
        ax.plot(x, y, color="#cccccc", lw=0.8, ls=(0, (6, 4)))
    for w in res.plan.fire_lines:
        x, y = w.xy
        ax.plot(x, y, color="#ff4444", lw=1.5, ls="-.", alpha=0.7)
    for d in res.designs:
        c = d.room.poly.representative_point()
        ax.text(c.x, c.y, f"{d.room.name}\n{d.room.area_m2:.1f}m²", fontsize=6, ha="center", color="#444")
        for (x, y, kw) in d.indoor_units:
            if "R" in systems:
                _emit_mpl(ax, SY.indoor_unit(x, y, kw, d.ac_kind), color["R"], lw=0.8)
    for s, routes in res.routes.items():
        if s not in systems:
            continue
        lw = 2.2 if s in DUCTS else 1.2
        ls = SY.LINE_STYLE[s][3] if s in SY.LINE_STYLE else "-"
        for rt in routes:
            for a, b, lab in rt.segments:
                a2, b2 = _off(a, s), _off(b, s)
                w = _duct_w(lab) if s in DUCTS else 0
                if w:
                    ol = _duct_outline(a2, b2, w)
                    if ol:
                        (p1, q1), (p2, q2) = ol
                        ax.add_patch(plt.Polygon([p1, q1, q2, p2], closed=True, fc=color[s], ec=color[s],
                                                 alpha=0.35, lw=0.6))
                ax.plot([a2[0], b2[0]], [a2[1], b2[1]], color=color[s], lw=0.8 if w else lw, ls=ls)
                if math.dist(a, b) >= 2000:
                    ax.text((a2[0] + b2[0]) / 2, (a2[1] + b2[1]) / 2, lab, fontsize=5, color=color[s],
                            rotation=90 if abs(a[0] - b[0]) < 1 else 0)
            for t in rt.terminals:
                if s == "SP":
                    _emit_mpl(ax, SY.aux_hydrant(t.x, t.y) if t.label == "補助散水栓"
                              else SY.sp_head(t.x, t.y, _sp_kind(res, t)), color[s], lw=0.5)
                elif s in ("EA", "OA"):
                    _emit_mpl(ax, (SY.supply_fan if s == "OA" else SY.ceiling_fan)(t.x, t.y, t.load), color[s], lw=0.6)
                else:
                    mk = {"FH": "D", "SE": "s"}.get(s, ".")
                    ax.plot(t.x, t.y, marker=mk, color=color[s], ms=4, mfc="none")
                if t.radius:
                    ax.add_patch(Circle((t.x, t.y), t.radius, fill=False, ec=color[s], lw=0.4,
                                        ls=(0, (4, 3)), alpha=0.8))
    for p, syss in res.sources.items():
        name = "/".join(dict.fromkeys(syss)) if (syss in (["屋外機"], ["屋外桝"]) or all(any(k in x for k in _NOT_RISER) for x in syss)) \
            else "立管(" + "/".join(syss) + ")"
        if p and _src_visible(syss, systems):
            sym = SY.for_source(p[0], p[1], syss)
            if sym is not None:
                _emit_mpl(ax, sym, "k", lw=0.6)
                if not any(k in name for k in ("消火器", "屋外桝", "竪樋")):
                    ax.text(p[0] + 600, p[1] - 500, name, fontsize=5)
            else:
                _emit_mpl(ax, SY.riser(*p), "k", lw=0.8)
                ax.text(p[0] + 300, p[1] + 300, name, fontsize=6)
    for pe in res.penetrations:
        if pe.system in systems:
            ax.plot(pe.x, pe.y, marker="^", color="red", ms=6)
    seen = []
    for x, y, s, text in res.marks:
        if s in systems:
            near = sum(math.dist((x, y), o) < 3000 for o in seen)        # 近い印どうしの文字は上へずらす
            seen.append((x, y))
            left = x < res.plan.outline.centroid.x                       # 建物の外側へ書く
            ax.plot(x, y, marker="^", color="red", ms=8, mfc="none", mew=1.4, zorder=9)
            ax.annotate("▲ " + text, (x, y), xytext=(-10 if left else 10, 9 * near - 3), textcoords="offset points", ha="right" if left else "left",
                        fontsize=7, color="red", zorder=9, annotation_clip=False)
    for si in res.section:
        if si.system in systems:
            ax.plot(si.x, si.y, marker="!" if False else "X", color="black", ms=6)
    handles = [plt.Line2D([], [], color=color[s], ls=SY.LINE_STYLE[s][3], label=f"{s} {rules.SYSTEMS[s][0]}")
               for s in systems if s in res.routes]
    if res.penetrations:
        handles.append(plt.Line2D([], [], color="red", marker="^", ls="", label="区画貫通処理/FD"))
    if res.section:
        handles.append(plt.Line2D([], [], color="black", marker="X", ls="", label="納まり要検討"))
    ax.legend(handles=handles, loc="upper right", fontsize=7)
    ax.set_aspect("equal")
    ax.set_title(title)
    ax.axis("off")
    if view:
        ax.set_xlim(view[0], view[2])
        ax.set_ylim(view[1], view[3])
        for t in ax.texts:            # 範囲の外の文字が図の外へはみ出さないように切る
            t.set_clip_on(True)
            t.set_clip_box(ax.bbox)
    fig.tight_layout()
    fig.savefig(out_path, dpi=160)
    plt.close(fig)


def _hygiene_lines(res: Result, cond) -> list:
    """1人毎時30m3 とビル管理法の空気環境の基準の確認（厚生労働省 令和4年6月30日版）。"""
    from .requirements import hygiene_building
    ds = [d for d in res.designs if d.persons and d.vent_req_m3h]
    if not ds:
        return []
    Q = rules.VENT_PER_PERSON
    spec = hygiene_building(cond)
    L = ["", "### 2-2. 1人毎時30m³とビル管理法の空気環境の基準（厚生労働省 令和4年6月30日版）", "",
         (f"延べ {cond.total_area:.0f}m² で**特定建築物に当たります**。次の基準に従った維持管理が義務です。" if spec else
          f"延べ {cond.total_area:.0f}m² で特定建築物（店舗等で 3,000m² 以上）には当たりません。次の基準に従うよう努める義務があります。"), "",
         "| 項目 | 基準 | この図での扱い |", "|---|---|---|"]
    L += [f"| {a} | {b} | {c} |" for a, b, c in rules.BLDG_HYGIENE_AIR]
    L += ["", "| 室名 | 想定人数 | 必要な外気 m³/h | 図の排気 m³/h | 図の排気でまかなえる人数 | 判定 |", "|---|---|---|---|---|---|"]
    for d in ds:
        ok = d.exhaust_m3h >= Q * d.persons - 0.5
        L.append(f"| {d.room.name or '-'} | {d.persons:.1f} | {Q * d.persons:.0f} | {d.exhaust_m3h:.0f} | "
                 f"{d.exhaust_m3h / Q:.1f} | " + ("足りる" if ok else f"{Q * d.persons - d.exhaust_m3h:.0f} m³/h を空調の外気取入れ等で確保") + " |")
    shops = [d for d in ds if d.room.use == "shop"]
    if shops:
        need = sum(Q * d.persons for d in shops)
        ex = sum(d.exhaust_m3h for d in res.designs)
        L += ["", f"売場の合計: {sum(d.persons for d in shops):.0f} 人 × {Q:.0f} = {need:.0f} m³/h。図の排気は建物全体で {ex:.0f} m³/h。"
              + (f"売場には給気ファン・給気口で {res.shop_oa_m3h:.0f} m³/h を入れています（建物全体の釣り合いは「11」）。" if getattr(res, "shop_oa_m3h", 0) else
                 f"売場へ入れる外気が排気より {need - ex:.0f} m³/h 多くなるため、その分の排気口（全熱交換器・排気ファン）も要ります。"
                 if need > ex else "外気は売場へ入れてバックヤードから出す流れにすれば、排気の量は足ります。")
              + "外気の量が足りないときは、在館人数の上限を下げて1人毎時30m³を守る方法もあります。"]
    sales = [d for d in shops if not any(k in (d.room.name or "") for k in rules.SHOP_SEAT_NAMES)]
    if sales:
        A = sum(d.room.area_m2 for d in sales)
        L += ["", f"物販の売場 {A:.1f}m² の外気量は、1人あたりの面積の決め方で次のように変わります（建物条件 shop_area_per_person）。", "",
              "| 1人あたり m² | 根拠 | 人数 | 1人毎時30m³ | 建築基準法の下限 1人毎時20m³ |", "|---|---|---|---|---|"]
        n0 = A / sum(d.persons for d in sales)
        L += [f"| {'**' if abs(n - n0) < 0.01 else ''}{n:g}{'（採用）**' if abs(n - n0) < 0.01 else ''} | {t} | {A / n:.0f} | {Q * A / n:.0f} | "
              f"{rules.VENT_LAW_PER_PERSON * A / n:.0f} |" for n, t in rules.SHOP_N_TABLE]
    L += ["", "#### 換気の根拠", ""]
    if sales:
        L += [f"売場の人数は {n0:g} m²/人で計算しています。"
              + (f"{rules.SHOP_N_DECISION}しました。確認申請先が 3 m²/人を求める場合は、風量を見直します。" if abs(n0 - rules.SHOP_N_DEFAULT) < 0.01
                 else "建物条件（shop_area_per_person・vent_n3）で指定した値です。"), ""]
    L += ["| 決めたこと | 値 | 理由 | 出典 |", "|---|---|---|---|"]
    L += ["| " + " | ".join(row) + " |" for row in rules.VENT_SOURCES if sales or not row[0].startswith("売場")]
    return L


def report_lines(res: Result, cond) -> list:
    sp_r = rules.sp_distance(cond.structure, cond.hs_sprinkler, cond.sp_radius)
    fl = res.floor
    L = [f"## {fl.name}（平面図: `{res.plan.source_path}`）", "",
         "### 1. 必要設備の自動判定", "", "| 設備 | 判定 | 根拠 |", "|---|---|---|"]
    for j in res.judgements.values():
        L.append(f"| {j.name} | {'**必要**' if j.required else '不要'} | {j.basis} |")
    L += ["", "### 2. 室一覧と換気量（建築基準法施行令20条の2・20条の3・20条の8）", "",
          "| 室名 | 用途 | 面積m² | 必要換気量 m³/h | 根拠 | 排気量 m³/h | 根拠 |", "|---|---|---|---|---|---|---|"]
    for d in res.designs:
        r = d.room
        L.append(f"| {r.name or '-'} | {r.use} | {r.area_m2:.1f} | {d.vent_req_m3h:.0f} | {d.vent_basis or '-'} | "
                 f"{d.exhaust_m3h:.0f} | {d.exhaust_basis or '-'} |")
    L += _hygiene_lines(res, cond)
    _pk = (("室ごとの空冷パッケージ・本工事" if getattr(res, "ac_package_main", False) else "室ごとの空冷パッケージ・別途工事")
           if getattr(res, "ac_package", False) else "ビル用マルチ")
    if getattr(res, "existing_ac", False):
        _pk = "既存空調を再利用・新設なし。下表は冷房負荷の参考"
    L += ["", "### 3. 空調（" + _pk
          + ", 概算原単位）", "", "| 室名 | 面積m² | 冷房負荷kW | 室内機 |", "|---|---|---|---|"]
    for d in res.designs:
        if d.indoor_units:
            L.append(f"| {d.room.name} | {d.room.area_m2:.1f} | {d.cooling_kw:.1f} | "
                     + " ＋ ".join(f"{n}台 × {k}kW" for k, n in Counter(u[2] for u in d.indoor_units).items()) + " |")
    L += ["", f"冷房負荷合計 {sum(d.cooling_kw for d in res.designs):.1f} kW", ""]
    L += ["### 4. 衛生器具と負荷単位（SHASE-S206）", "", "| 室名 | 器具 | 給水FU | 排水DFU |", "|---|---|---|---|"]
    for d in res.designs:
        for f in d.room.fixtures:
            name, fu, dfu, *_ = rules.FIXTURES[f.kind]
            L.append(f"| {d.room.name} | {name} | {fu} | {dfu} |")
    L += [""]
    if any(d.sp_heads for d in res.designs):
        L += ["### 5. スプリンクラー（消防法施行規則13条の2）", "",
              f"水平距離 R = {sp_r:g} m の円で天井全域を包含（正方形配置 間隔 R√2）", "",
              "根拠: 消防法17条1項 → 施行令12条2項2号イ → 施行規則13条の2第3項。" +
              (f"高感度型ヘッドは R = X・r（X = {rules.SP_X['fireproof' if cond.structure == 'fireproof' else 'other']:g}、r = {cond.sp_radius or rules.SP_HS_RADIUS:g} m"
               + ("、機器表の有効散水半径）。" if cond.sp_radius else "、機器表に記載がないので高感度型の下限）。") if cond.hs_sprinkler or cond.sp_radius >= rules.SP_HS_RADIUS else
               "標準型ヘッドは、耐火建築物 2.3m・それ以外 2.1m。"), "", "| 室名 | ヘッド数 |", "|---|---|"]
        L += [f"| {d.room.name} | {d.sp_heads} |" for d in res.designs if d.sp_heads]
        L += ["", f"合計 {sum(d.sp_heads for d in res.designs)} 個", ""]
        if getattr(res, "sp_alt", None):
            L += [f"- 有効散水半径が {res.sp_alt[0]:g}m の型なら 約{res.sp_alt[1]} 個です。どちらの型になるかは意匠図では決まりません（過去の店は 2.6m が 天理嘉幡・桂川土居・関片倉・下関長府・御所・滝沢など、2.8m が 富田林・日向日知屋・須恵旅石・桜井粟殿・都農など）。"
                  "消火設備の機器表の値を、建物条件 sp_radius に入れてください", ""]
        # 水源・ポンプ（規則13条の6第1項・第2項, 規則14条1項11号）: 同時開放個数 × 1.6m3、× 90 L/min ★
        hs = bool(getattr(cond, "hs_sprinkler", False))
        big = str(getattr(cond, "fire_use", "")).startswith("4")
        nh = modes.sp_heads(cond)
        n_law = rules.sp_simultaneous(cond.fire_use, (cond.sp_radius or rules.SP_HS_RADIUS) if hs else 0, cond.floors_above)
        L += [f"- 水源: 同時開放 {nh} 個（{'(4)項' if big else '一般'}・{'高感度型' if hs else '標準型'}、規則13条の6第1項）"
              f" × 1.6 m³ = {nh * 1.6:.1f} m³ 以上",
              f"- 加圧送水装置: {nh} 個 × 90 L/min = {nh * 90} L/min 以上（規則14条1項11号）。"
              "揚程は配管摩擦損失＋落差＋ヘッド放水圧0.1MPaで別途算定"]
        if owner_std.water_12(cond):
            L += [f"- {owner_std.WATER_12_NOTE}"]
        if nh > n_law:
            L += [f"- 条文の個数は {n_law} 個です。落としどころ版は、過去の店の機器表（宮田・おいらせ・富田林）に合わせて {nh} 個としました（条文より多い側）"]
        elif hs and nh < modes.SP_HEADS_MIN and big and (getattr(cond, "owner_standard", "") or "").lower() == "trial":
            L += [f"- TRIAL の過去の店の機器表は、有効散水半径 2.8m でも {modes.SP_HEADS_MIN} 個・{modes.SP_HEADS_MIN * 1.6:.1f} m³ です（宮田・おいらせ・富田林）。水槽とポンプは、機器表の値を確かめてください"]
        L += [""]
    if "FH" in res.routes:
        n = sum(len(rt.terminals) for rt in res.routes["FH"])
        L += ["### 6. 屋内消火栓（令11条3項）", "", f"1号消火栓 {n} 箇所（ホース接続口まで水平距離25m以内で階全域を包含）", ""]
    if "SE" in res.routes:
        L += ["### 7. 機械排煙（令126条の3）", "", "| 室名 | 面積m² | 排煙量 m³/min |", "|---|---|---|"]
        L += [f"| {d.room.name} | {d.room.area_m2:.1f} | {d.smoke_m3min:.0f} |" for d in res.designs if d.smoke_m3min]
        L += ["", f"排煙機風量 {res.floor_loads.get('SE', 0):.0f} m³/min 以上（120m³/min以上かつ1m³/min·m²、2区画以上は最大区画×2）", ""]
    L += ["### 8. 防火区画・竪穴区画の貫通処理", ""]
    if res.penetrations:
        L += ["| 系統 | 区画 | 位置(mm) | 処理 |", "|---|---|---|---|"]
        L += [f"| {rules.SYSTEMS[p.system][0]} | {p.kind} | ({p.x:.0f}, {p.y:.0f}) | {p.treatment} |" for p in res.penetrations]
    else:
        L += ["図面に防火区画レイヤがなく、竪穴区画の対象（地上3階以上または地階あり）にも該当しないため、検出なし。"]
    L += ["", "### 9. 断面の納まりチェック", ""] + [f"- {x}" for x in res.section_summary] + [""]
    if res.section:
        L += ["| 系統 | 位置(mm) | 内容 |", "|---|---|---|"]
        L += [f"| {rules.SYSTEMS[s.system][0]} | ({s.x:.0f}, {s.y:.0f}) | {s.message} |" for s in res.section]
    else:
        L += ["納まり上の問題は検出されませんでした。"]
    L += ["", "### 10. 確認事項・警告", ""] + [f"- {w}" for w in res.warnings] + [""]
    from . import selfcheck
    L += selfcheck.table(res)
    from . import laws
    L += laws.table(res)
    L += modes.table(res, cond)
    return L


SOURCES = ["## 採用基準値の出典", "",
           "- 換気: 建築基準法施行令 第20条の2, 第20条の3, 第20条の8 / 昭45建告1826",
           "- 換気の指標: 厚生労働省「換気の悪い密閉空間を改善するための換気の方法」（令和4年6月30日版）1人毎時30m³、ビル管理法の空気環境の基準",
           "- 排煙: 建築基準法施行令 第126条の2, 第126条の3",
           "- 防火区画貫通: 建築基準法施行令 第112条20項・21項, 第129条の2の4第1項7号, 昭48建告2565",
           "- 衛生: SHASE-S206（空調・衛生技術データブック 図表N-2〜N-4 / 給排水・衛生設備計画設計の実務の知識 表2・32）",
           "- 消防: 消防法施行令 第11条, 第12条, 第21条 / 同施行規則 第12条, 第13条〜13条の6",
           "- ★印の値（rules.py）は参考PDFのOCRで表の数値が判読できず一般値を採用。要確認。"]


def write_report(res: Result, out_path: str, cond):
    L = ["# 設備自動作図 設計計算書（概略）", "",
         "> 自動判定は主要条文による一次判定です。実施設計では熱負荷計算・水理計算・所轄行政庁/消防との協議を行ってください。", ""]
    L += report_lines(res, cond) + SOURCES
    open(out_path, "w", encoding="utf-8").write("\n".join(L))


def write_building_report(B, out_path: str):
    from .conditions import FIRE_USES
    c = B.cond
    L = ["# 設備自動作図 設計計算書（建物全体）", "",
         f"- 用途: ({c.fire_use}) {FIRE_USES.get(c.fire_use, '')} / 延べ面積 {c.total_area:.0f} m² / "
         f"地上{c.floors_above}階 地下{c.floors_below}階 / 構造 {c.structure}", "",
         "> 自動判定は主要条文による一次判定です。実施設計では所轄行政庁/消防との協議を行ってください。", "",
         ]
    if getattr(B, "spec", None):
        sp = B.spec
        L += ["## 特記仕様書からの読取り", "",
              f"- 読取りページ: {sp.pages}（{'OCR' if sp.ocr_used else '文字情報'}）",
              f"- 建物概要: {sp.info}", "", "| 設備 | ●印 | 読み取った行 |", "|---|---|---|"]
        L += [f"| {k} | {'●' if v else '－'} | {sp.evidence.get(k, '')[:60]} |" for k, v in sp.flags.items()]
        L += [""]
    from . import koji_kubun
    L += koji_kubun.report_lines(B)
    if c.local_rules:
        L += ["## 追加ルール（条例・行政指導・施主標準・令32条特例）", ""]
        hint = getattr(c, "_fire_hint", None)
        L += [f"- {r.get('key')}: {'必要' if r.get('required', True) else '不要'} … {r.get('basis', '')}"
              + (f"（平面図の「{hint[1][:30]}」により適用しない）" if hint and r.get('key') == 'SP' and '標準' in str(r.get('basis', '')) else "")
              for r in c.local_rules]
        L += [""]
    ks = [k for r in B.floors for k in r.kitchens]
    if ks:
        L += ["## 厨房図からの読取り（給水・給湯・排水の接続点）", "",
              "| 図面 | 頁 | 室 | 給水 | 給湯 | 排水 | うち間接排水 | 引出線なし | 回転 | 一致度 |", "|---|---|---|---|---|---|---|---|---|---|"]
        L += [f"| {os.path.basename(k['path'])} | {k['page']} | {k['room']} | {k['n']['CW']} | {k['n']['HW']} | {k['n']['D']} | "
              f"{k['indirect']} | {k['no_leader']} | {k['rotation']}° | {k['score']} |" for k in ks]
        L += ["", "> 接続口径から負荷単位を換算しています（rules.KITCHEN_FU_BY_SIZE ほか★）。引出線が追えなかった注記は文字位置で代用しています。", ""]
    L += ["## 立管サイズ（上階からの累計）", ""]
    if B.risers:
        keys = list(dict.fromkeys(k for r in B.risers for k in r))
        L += ["| " + " | ".join(keys) + " |", "|" + "---|" * len(keys)]
        L += ["| " + " | ".join(r.get(k, "") for k in keys) + " |" for r in B.risers]
    L += ["", "## 他階との取り合い", ""] + ([f"- {w}" for w in B.warnings if "PSの位置" in w] or ["- 立管位置は各階で整合しています。"]) + [""]
    for r in B.floors:
        L += report_lines(r, c)
    L += SOURCES
    open(out_path, "w", encoding="utf-8").write("\n".join(L))


def write_riser_dxf(B, out_path: str):
    """系統図（立管図）: 各階の床線と立管、各階分岐負荷・立管サイズを描く。"""
    import ezdxf
    doc = _new_dxf()
    doc.header["$INSUNITS"] = 4
    doc.styles.add("JP", font="msgothic.ttc")
    msp = doc.modelspace()
    cols = [k for k in ["給水立管", "給湯立管", "排水立管", "通気立管", "SP立管", "消火栓立管", "排煙立ダクト"]
            if any(k in r for r in B.risers)]
    code = {"給水立管": "CW", "給湯立管": "HW", "排水立管": "D", "通気立管": "V", "SP立管": "SP",
            "消火栓立管": "FH", "排煙立ダクト": "SE"}
    for k in cols:
        lay = rules.SYSTEMS[code[k]]
        if lay[1] not in doc.layers:
            doc.layers.add(lay[1], color=lay[2])
    doc.layers.add("系統図-床", color=8)
    floors = B.floors
    n = len(floors)
    H = 4000
    W = 3000 * (len(cols) + 1)
    for i, r in enumerate(floors):
        y = (n - i - 1) * H
        msp.add_line((0, y), (W, y), dxfattribs={"layer": "系統図-床"})
        msp.add_text(f"{r.floor.name} FL", dxfattribs={"style": "JP", "height": 250, "layer": "系統図-床"}).set_placement((-1500, y + 100))
        row = B.risers[i]
        for j, k in enumerate(cols):
            x = 3000 * (j + 1)
            if k not in row:
                continue
            lay = rules.SYSTEMS[code[k]][1]
            msp.add_line((x, y), (x, y + H), dxfattribs={"layer": lay})
            msp.add_line((x, y + H * 0.6), (x + 1200, y + H * 0.6), dxfattribs={"layer": lay})
            msp.add_text(row[k], dxfattribs={"style": "JP", "height": 160, "layer": lay, "rotation": 90}
                         ).set_placement((x - 100, y + 300))
            fl = r.floor_loads.get(code[k], 0)
            if fl:
                msp.add_text(f"{fl:.0f}", dxfattribs={"style": "JP", "height": 140, "layer": lay}
                             ).set_placement((x + 200, y + H * 0.6 + 100))
    msp.add_line((0, n * H), (W, n * H), dxfattribs={"layer": "系統図-床"})
    msp.add_text("RF", dxfattribs={"style": "JP", "height": 250, "layer": "系統図-床"}).set_placement((-1500, n * H + 100))
    for j, k in enumerate(cols):
        msp.add_text(k, dxfattribs={"style": "JP", "height": 220, "layer": "系統図-床"}).set_placement((3000 * (j + 1) - 400, n * H + 600))
    msp.add_text("設備系統図（立管図）自動作図　※分岐の数値は各階負荷（FU/DFU/個数/m3/min）",
                 dxfattribs={"style": "JP", "height": 250, "layer": "系統図-床"}).set_placement((0, n * H + 1300))
    _save(doc, out_path)


def _bview(r):
    """外構の配管が建物から大きく離れるとき、平面図は建物まわりだけを描く（離れなければ None＝全体）。"""
    if r.plan.outline is None or r.plan.outline.is_empty:
        return None
    x0, y0, x1, y1 = r.plan.outline.bounds
    pts = [p for rs in r.routes.values() for rt in rs for a, b, _ in rt.segments for p in (a, b)]
    m = 0.4 * max(x1 - x0, y1 - y0)
    if not any(x < x0 - m or x > x1 + m or y < y0 - m or y > y1 + m for x, y in pts):
        return None
    k = 0.15 * max(x1 - x0, y1 - y0)
    return (x0 - k, y0 - k, x1 + k, y1 + k)


def _extra_views(r, cond, systems):
    """追加で描く範囲: 建物条件 detail_views（拡大図）と、外構の配管があるときの敷地全体。"""
    out = [(v["name"], tuple(v["box"])) for v in getattr(cond, "detail_views", None) or []
           if not v.get("floor") or v["floor"] == r.floor.name]
    if _bview(r) and "RD" in systems:
        out.append(("敷地全体", None))
    return out


def export_all(B, out_dir: str) -> list:
    """建物全体の結果を出力し、出力ファイルのパス一覧を返す。"""
    import os
    os.makedirs(out_dir, exist_ok=True)
    files = []
    for r in B.floors:
        base = r.floor.name
        f = os.path.join(out_dir, f"{base}_設備全体.dxf")
        write_dxf(r, f)
        files.append(f)
        for g, systems in DRAWING_GROUPS.items():
            if any(s in r.routes for s in systems):
                for ext, fn in (("dxf", write_dxf), ("png", None)):
                    path = os.path.join(out_dir, f"{base}_{g}.{ext}")
                    if fn:
                        fn(r, path, systems)
                    else:
                        write_png(r, path, systems, modes.title(B.cond, f"{base} {g}設備 平面図（自動作図）"), _bview(r))
                    files.append(path)
                for nm, box in _extra_views(r, B.cond, systems):
                    path = os.path.join(out_dir, f"{base}_{g}_{nm}.png")
                    write_png(r, path, systems, modes.title(B.cond, f"{base} {g}設備 {nm}（自動作図）"), box)
                    files.append(path)
        path = os.path.join(out_dir, f"{base}_設備全体.png")
        write_png(r, path, None, modes.title(B.cond, f"{base} 設備全体（自動作図）"), _bview(r))
        files.append(path)
    path = os.path.join(out_dir, "系統図.dxf")
    write_riser_dxf(B, path)
    files.append(path)
    path = os.path.join(out_dir, "設計計算書.md")
    write_building_report(B, path)
    files.append(path)
    from . import takeoff
    path = os.path.join(out_dir, "材料拾い表.xlsx")
    takeoff.write_xlsx(B, path)
    files.append(path)
    return files


def make_zip(paths, dest):
    """成果物をZIPにまとめる。日本語のファイル名がWindows（エクスプローラー・Lhaplus等）で
    文字化けしないよう、ファイル名は Shift-JIS（cp932）で格納する。dest はパスまたはファイルオブジェクト。"""
    import zipfile

    class _Info(zipfile.ZipInfo):
        def _encodeFilenameFlags(self):
            try:
                return self.filename.encode("cp932"), self.flag_bits & ~0x800
            except UnicodeEncodeError:
                return super()._encodeFilenameFlags()

    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for p in paths:
            zi = _Info.from_file(p, os.path.basename(p))
            zi.compress_type = zipfile.ZIP_DEFLATED
            with open(p, "rb") as f:
                z.writestr(zi, f.read())
    return dest
