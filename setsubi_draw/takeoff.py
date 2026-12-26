"""作図結果からの材料拾い（数量集計）。

- 直管: 作図した区間の長さを系統・サイズ別に集計（m）。立管は階高から求める。
- 継手: 経路の折れ点・分岐点・サイズの変わる点から、エルボ・チーズ・レジューサを数える。
- 器具・機器: 衛生器具、吹出口・排気口、SPヘッド・補助散水栓・消火栓、排煙口、室内機・屋外機、桝など。
- 区画貫通: 防火ダンパー（FD/HFD）と配管の区画貫通処理の箇所数。

数量は図面上の拾い（実長）で、割増率は Excel 上で変更できる。材質は特記仕様書が優先（rules.MATERIALS は標準の仮定）。
"""
from __future__ import annotations

import math
import re
from collections import defaultdict

from . import owner_std
from . import rules

DUCTS = ("OA", "EA", "SE", "SA", "RA")
PIPE_ORDER = ["CW", "HW", "D", "V", "DR", "R", "SP", "FH", "OA", "EA", "SE", "SA", "RA"]


def _size(lab: str):
    """区間ラベル → (サイズ表示, 並べ替え用の数値)"""
    if lab.startswith("R "):                  # 冷媒（例: R φ9.52/φ15.88 → 液管/ガス管）
        sz = lab[2:].strip()
        nums = re.findall(r"\d+(?:\.\d+)?", sz)
        return sz, float(nums[-1]) if nums else 0.0
    m = re.search(r"φ(\d+)", lab)
    if m:
        return f"φ{m.group(1)}", float(m.group(1))
    m = re.search(r"(\d+)x(\d+)", lab)
    if m:
        return f"{m.group(1)}×{m.group(2)}", float(m.group(1)) * float(m.group(2)) / 100
    m = re.search(r"(\d+(?:\.\d+)?)A", lab)
    if m:
        return f"{m.group(1)}A", float(m.group(1))
    return lab, 0.0


def _material(s: str, buried: bool = False) -> str:
    m = rules.MATERIALS.get(s, "")
    if buried and s == "D":
        return rules.MATERIALS.get("D_buried", m)
    return m


class Takeoff:
    def __init__(self):
        # (系統, 区分, 品名, 材質, サイズ, 単位, 並べ替え) -> {階: 数量}
        self.q = defaultdict(lambda: defaultdict(float))
        self.detail = []        # 区間明細
        self.notes = []

    def add(self, floor, s, cat, name, mat, size, unit, val, order=0.0):
        self.q[(s, cat, name, mat, size, unit, order)][floor] += val


def _fittings(segs):
    """区間 [(a, b, lab)] から継手を数える。戻り値: [(品名, サイズ表示, 並べ替え)]"""
    key = lambda p: (round(p[0]), round(p[1]))
    inc = defaultdict(list)       # 点 -> [(方向単位ベクトル, サイズ数値, サイズ表示)]
    for a, b, lab in segs:
        L = math.dist(a, b)
        if L < 1:
            continue
        sz, v = _size(lab)
        u = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
        inc[key(a)].append((u, v, sz))
        inc[key(b)].append(((-u[0], -u[1]), v, sz))
    out = []
    for p, es in inc.items():
        n = len(es)
        if n < 2:
            continue
        es = sorted(es, key=lambda e: -e[1])
        big, small = es[0], es[-1]
        if n == 2:
            (u1, v1, s1), (u2, v2, s2) = es
            dot = u1[0] * u2[0] + u1[1] * u2[1]
            if dot < -0.99:           # 一直線
                if s1 != s2:
                    out.append(("レジューサ（径違い）", f"{s1}×{s2}", v1))
            else:
                out.append(("エルボ 90°" if abs(dot) < 0.2 else "エルボ 45°",
                            s1 if s1 == s2 else f"{s1}×{s2}", v1))
        else:
            for _ in range(n - 2):    # 4方向は チーズ2個として数える
                out.append(("チーズ（T）", big[2] if big[2] == small[2] else f"{big[2]}×{small[2]}", big[1]))
    return out


def compute(B) -> Takeoff:
    T = Takeoff()
    floors = sorted(B.floors, key=lambda r: r.floor.level)
    lowest = floors[0].floor.level if floors else 0
    cond = B.cond
    for r in floors:
        fl = r.floor.name
        buried_floor = r.floor.level == lowest and cond.floors_below == 0
        for s, routes in r.routes.items():
            name = rules.SYSTEMS[s][0]
            is_duct = s in DUCTS
            for rt in routes:
                for a, b, lab in rt.segments:
                    if "ピット" in lab and s == "R":      # 床のピットの線は管ではない
                        continue
                    L = math.dist(a, b) / 1000
                    sz, v = _size(lab)
                    bur = s == "D" and buried_floor
                    T.add(fl, s, "1 直管" if not is_duct else "1 ダクト", name + ("（埋設）" if bur else ""),
                          "自由勾配側溝（開発図）" if "側溝" in lab else "コルゲート管（開発図）" if "コルゲート" in lab else _material(s, bur),
                          sz, "m", L, v)
                    T.detail.append((fl, s, sz, round(a[0]), round(a[1]), round(b[0]), round(b[1]), round(L, 2),
                                     "埋設" if bur else ""))
                for fname, sz, v in _fittings(rt.segments):
                    if s == "R" and fname.startswith("チーズ"):
                        fname = "冷媒分岐管（メーカー指定品）"
                    elif s == "R" and fname.startswith("レジューサ"):
                        continue          # 冷媒の径違いは分岐管に含む
                    T.add(fl, s, "2 継手", fname, "", sz, "個", 1, v)
                # 末端
                for t in rt.terminals:
                    if s in ("OA", "EA"):
                        sz = _end_size(rt.segments, t)
                        nm = "給気ファン（有圧換気扇・消音・フィルター付）" if "給気ファン" in (t.label or "") else "給気口（天井・壁）" if s == "OA" else "排気口（天井）"
                        T.add(fl, s, "3 器具・機器", nm, "", f"{t.load:.0f}m3/h" if "給気ファン" in nm else sz, "台" if "給気ファン" in nm else "個", 1)
                    elif s == "SE":
                        T.add(fl, s, "3 器具・機器", "排煙口", "", "", "個", 1)
                    elif s == "SP":
                        T.add(fl, s, "3 器具・機器", t.label or "SPヘッド", "", "", "個", 1)
                    elif s == "FH":
                        T.add(fl, s, "3 器具・機器", "屋内消火栓箱（ホース・ノズル一式）", "", "", "組", 1)
                    elif s in ("CW", "HW") and t.label and t.label not in _FIX_NAMES and t.room_id >= 0:
                        T.add(fl, s, "3 器具・機器", f"機器接続（{t.label}）", "", f"{t.min_size}A" if t.min_size else "",
                              "箇所", 1)
                if s in ("OA", "EA") and rt.segments:
                    # 外壁側の端（ベントキャップ・ガラリ）
                    sz = _end_size(rt.segments, None, rt.source)
                    T.add(fl, s, "3 器具・機器", "排気ベントキャップ" if s == "EA" else "外気取入ベントキャップ",
                          "", sz, "個", 1)
        # 衛生器具
        trial = owner_std.is_trial(cond)
        for rm in r.plan.rooms:
            for f in rm.fixtures:
                nm = rules.FIXTURES[f.kind][0]
                if trial and f.kind == "kitchen":
                    # TRIAL標準: 作業室の流し台は建築工事（器具表に載らない）。接続だけを計上
                    T.add(fl, "CW", "3 器具・機器", "流し台接続（流し台は建築工事）", "", rm.name or "", "箇所", 1)
                    continue
                pit = f.kind in ("sump", "floor_drain")
                T.add(fl, "D" if pit else "CW", "3 器具・機器", nm, "", "", "箇所" if pit else "組", 1)
        # 局所給湯の電気温水器（各室1台で計上。台数・容量は平面詳細図の補強記載・厨房機器表で確認）
        for nm in getattr(r, "local_heaters", None) or []:
            T.add(fl, "CW", "3 器具・機器", "電気温水器（貯湯式 14L・局所給湯）接続" if trial else "電気温水器（貯湯式・局所給湯）接続",
                  "", nm, "台", 1)
        for nm, desc in getattr(r, "local_instant", None) or []:
            T.add(fl, "CW", "3 器具・機器", desc + " 接続", "", nm, "台", 1)
        for nm, kw in getattr(r, "cold_heaters", None) or []:
            T.add(fl, "R", "3 器具・機器", "電気ヒーター（暖房・凍結防止、別途工事）", f"{kw:g}kW", nm, "台", 1)
        # 空調
        for d in r.designs if not getattr(r, "existing_ac", False) else []:   # 既存空調の再利用は拾わない（GR大野城）
            for (_, _, kw) in d.indoor_units:
                T.add(fl, "R", "3 器具・機器", f"室内機（{ {'壁掛': '壁掛形', 'スポット': '天井埋込スポット形・冷房専用'}.get(d.ac_kind, d.ac_kind or '天井カセット形')}）", "", f"{kw}kW", "台", 1, float(kw))
        if len(r.routes.get("R", [])) > 1:
            for rt in r.routes["R"]:
                if not rt.terminals:                # 図面から写した線（冷媒ピットなど）は屋外機ではない
                    continue
                kw = sum(t.load for t in rt.terminals)
                T.add(fl, "R", "3 器具・機器", ("屋外機（空冷パッケージ）" if getattr(r, "ac_package_main", False) else "屋外機（空冷パッケージ・別途工事）") if getattr(r, "ac_package", False)
                      else "屋外機（ビル用マルチ）", "", f"{math.ceil(kw / 2) * 2:.0f}kW級", "台", 1)
        for d in r.designs:
            for v in getattr(d, "vent_units", None) or []:
                if v.get("wall"):
                    T.add(fl, "EA", "3 器具・機器", ("有圧換気扇（売場・壁付、ウェザーカバー付）" if d.room.use == "shop" else "有圧換気扇（壁付、ウェザーカバー付）"), "", f"{v['m3h']:.0f}m3/h", "台", 1)
        for xy, names in r.sources.items():
            for nm in names:
                if nm == "屋外機":
                    rr = r.routes.get("R", [])
                    if len(rr) > 1:     # 系統分けした屋外機: 系統ごとに1台（同じ位置に複数系統があっても系統ごと）
                        continue
                    kw = sum(k for d in r.designs for (_, _, k) in d.indoor_units)
                    n = max(1, math.ceil(kw / rules.OUTDOOR_UNIT_MAX_KW))
                    T.add(fl, "R", "3 器具・機器", "屋外機（ビル用マルチ）",
                          "", f"{kw / n:.0f}kW級（室内機計{kw:.0f}kW）", "台", n)
                elif nm.startswith("屋外桝（トラップ付き"):
                    T.add(fl, "D", "3 器具・機器", "屋外桝（トラップ付き・間接排水の出口）", "", "", "箇所", 1)
                elif nm == "屋外桝":
                    T.add(fl, "D", "3 器具・機器", "屋外桝（汚水・雑排水）", "", "", "箇所", 1)
                elif nm.startswith("パス"):
                    T.add(fl, "OA", "3 器具・機器", "パス（天井の制気口）" + ("・FD付" if "FD付" in nm else ""), "", nm.split()[1], "箇所", 1)
                elif nm.startswith("FE 送風機"):
                    T.add(fl, "EA", "3 器具・機器", "送風機（売場→倉庫）" + ("・防火ダンパー付" if "防火ダンパー" in nm else ""), "", nm.split()[2].split("（")[0], "台", 1)
                elif nm.startswith("エアー搬送ファン"):
                    T.add(fl, "OA", "3 器具・機器", "エアー搬送ファン", "", nm.split()[1], "台", 1)
                elif nm.startswith("EA 作業室天井内"):
                    T.add(fl, "EA", "3 器具・機器", "有圧換気扇（作業室天井内・温度で運転）", "", re.search(r"[\d.]+m3/h", nm).group(0), "台", 1)
                elif "グリース阻集器" in nm:
                    vol = re.search(r"(\d+型・実容量)?\d+L", nm)
                    T.add(fl, "D", "3 器具・機器", "グリース阻集器" + ("（屋外）" if "屋外" in nm else ""), "", vol.group(0) if vol else "", "台", 1)
                elif nm.startswith("消火器"):
                    T.add(fl, "SP", "3 器具・機器", "消火器", "", nm.split(None, 1)[-1], "本", 1)
                elif nm.startswith(("DT-1", "DT-2")):
                    T.add(fl, "D", "3 器具・機器", "カゴ付SUS排水桝 " + nm[:4], "", "", "箇所", 1)
                elif "受水槽" in nm:
                    T.add(fl, "CW", "3 器具・機器", "加圧給水ポンプ接続（受水槽まわり）", "", "", "式", 1)
        # 区画貫通
        for pe in r.penetrations:
            if pe.system in ("OA", "EA"):
                T.add(fl, pe.system, "4 区画貫通", "防火ダンパー FD", "", "", "個", 1)
            elif pe.system == "SE":
                T.add(fl, pe.system, "4 区画貫通", "防火ダンパー HFD（280℃）", "", "", "個", 1)
            else:
                T.add(fl, pe.system, "4 区画貫通", f"区画貫通処理（{pe.kind}）", "", "", "箇所", 1)
    # 立管（階高 × 上階の立管サイズ）
    risers = {row["階"]: row for row in B.risers}
    order = [r.floor for r in floors]
    keymap = {"給水立管": "CW", "給湯立管": "HW", "排水立管": "D", "通気立管": "V", "SP立管": "SP", "消火栓立管": "FH"}
    for lo, hi in zip(order, order[1:]):
        row = risers.get(hi.name, {})
        for k, s in keymap.items():
            if k in row:
                sz = re.match(r"(\d+)A", row[k])
                if not sz:
                    continue
                T.add(f"{lo.name}〜{hi.name}", s, "1 直管", rules.SYSTEMS[s][0] + "（立管）", _material(s),
                      f"{sz.group(1)}A", "m", lo.floor_height, float(sz.group(1)))
    if len(order) > 1:
        T.notes.append("立管は下の階の階高を長さとし、上の階の立管サイズで拾っています（屋上への通気の立上り・PS内の継手は含みません）。")
    T.notes.append("直管・ダクトは作図した中心線の実長です。割増率（既定: 配管・ダクト10%）はこの表で変更できます。")
    T.notes.append("材質は標準の仮定です。特記仕様書の指定を優先してください。")
    T.notes.append(f"屋外機は1台{rules.OUTDOOR_UNIT_MAX_KW:.0f}kWまでとして台数を出しています（上限を超える場合は図面上も系統を分け、屋外機を外壁上に仮置き）。")
    T.notes.append("保温・支持金物・スリーブ・弁類は含みません（必要なら直管の長さから算出します）。")
    return T


_FIX_NAMES = {v[0] for v in rules.FIXTURES.values()} | {"通気"}


def _end_size(segs, t, xy=None):
    """末端（または起点）に接する区間のサイズ"""
    p = (t.x, t.y) if t is not None else xy
    best, bd = "", 1e18
    for a, b, lab in segs:
        for q in (a, b):
            d = math.dist(p, q)
            if d < bd:
                bd, best = d, _size(lab)[0]
    return best if bd < 1500 else ""


def write_xlsx(B, path: str) -> str:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    T = compute(B)
    wb = Workbook()
    ws = wb.active
    ws.title = "材料拾い集計"
    floors = sorted({f for v in T.q.values() for f in v},
                    key=lambda f: ([r.floor.level for r in B.floors if r.floor.name == f.split("〜")[0]] or [0])[0] + (0.5 if "〜" in f else 0))
    head = ["系統", "区分", "品名", "材質", "サイズ", "単位"] + floors + ["計", "割増率", "割増後数量"]
    ws.append(["材料拾い表（自動作図からの集計）"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([])
    ws.append(head)
    hdr_row = 3
    fill = PatternFill("solid", fgColor="DDEBF7")
    thin = Side(style="thin", color="999999")
    for c in range(1, len(head) + 1):
        cell = ws.cell(hdr_row, c)
        cell.font = Font(bold=True)
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center")
    so = {s: i for i, s in enumerate(PIPE_ORDER)}
    keys = sorted(T.q, key=lambda k: (so.get(k[0], 99), k[1], k[2], k[6], k[4]))
    nf = len(floors)
    for k in keys:
        s, cat, name, mat, size, unit, _ = k
        vals = [round(T.q[k].get(f, 0), 1) if unit == "m" else (int(T.q[k][f]) if f in T.q[k] else None) for f in floors]
        vals = [v if v else None for v in vals]
        row = [f"{s} {rules.SYSTEMS[s][0]}", cat[2:], name, mat, size, unit] + vals
        ws.append(row)
        r = ws.max_row
        c0, c1 = get_column_letter(7), get_column_letter(6 + nf)
        ws.cell(r, 7 + nf, f"=SUM({c0}{r}:{c1}{r})")
        ws.cell(r, 8 + nf, 1.1 if unit == "m" else 1.0)
        tot = get_column_letter(7 + nf)
        ws.cell(r, 9 + nf, f"=ROUNDUP({tot}{r}*{get_column_letter(8 + nf)}{r},{1 if unit == 'm' else 0})")
        for c in range(1, len(head) + 1):
            ws.cell(r, c).border = Border(top=thin, bottom=thin, left=thin, right=thin)
    widths = [16, 12, 30, 36, 14, 6] + [10] * nf + [10, 8, 12]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = ws.cell(hdr_row + 1, 4)
    ws.append([])
    for n in T.notes:
        ws.append(["※ " + n])
    # 区間明細
    wd = wb.create_sheet("区間明細")
    wd.append(["階", "系統", "サイズ", "始点X[mm]", "始点Y[mm]", "終点X[mm]", "終点Y[mm]", "長さ[m]", "備考"])
    for c in range(1, 10):
        wd.cell(1, c).font = Font(bold=True)
        wd.cell(1, c).fill = fill
    for row in T.detail:
        wd.append(list(row))
    wd.freeze_panes = "A2"
    # 前提
    wp = wb.create_sheet("材質の前提")
    wp.append(["系統", "標準の材質（特記仕様書が優先）"])
    for s in PIPE_ORDER:
        if s in rules.MATERIALS:
            wp.append([f"{s} {rules.SYSTEMS[s][0]}", rules.MATERIALS[s]])
    wp.append(["D 排水（埋設）", rules.MATERIALS.get("D_buried", "")])
    wp.column_dimensions["A"].width = 18
    wp.column_dimensions["B"].width = 60
    wb.save(path)
    return path
