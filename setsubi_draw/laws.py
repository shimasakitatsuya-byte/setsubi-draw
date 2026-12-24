"""法規の確認表（設計計算書「12」）。

ユーザー指示（2026-12-23）: 一覧にある法令は、毎回すべて e-Gov 法令検索の条文で確かめる。
建物の条件と描いた図から、法令ごとに「この建物で効くか・条文の基準・図の値・判定」を出す。
判定は selfcheck と同じ ○ / 要確認 / × に「対象外」を加える。図から判断できない項目は ○ にせず「要確認」とする。
条文の数字は 2026-12-23 に e-Gov の現行条文で確かめた（CHECKED が空の法令は本文を読めていない）。条文は改正されるので、課題のたびに読み直す。
"""
from __future__ import annotations

import math
import re

from . import modes, rules
from .selfcheck import ASK, NG, OK

OUT = "対象外"
CHECKED = "2026-12-23"
EGOV = "https://laws.e-gov.go.jp/law/"
# 法令: (e-Gov の法令ID, 本文を確かめた日)
LAWS = {
    "建築基準法": ("325AC0000000201", CHECKED), "建築基準法施行令": ("325CO0000000338", CHECKED),
    "建築士法": ("325AC1000000202", CHECKED), "建築物省エネ法": ("427AC0000000053", CHECKED),
    "バリアフリー法施行令": ("418CO0000000379", CHECKED), "耐震改修促進法": ("407AC0000000123", CHECKED),
    "浄化槽法": ("358AC1000000043", CHECKED), "都市計画法": ("343AC0000000100", CHECKED),
    "消防法": ("323AC1000000186", CHECKED), "消防法施行令": ("336CO0000000037", CHECKED), "消防法施行規則": ("336M50000008006", CHECKED),
    "宅地造成及び特定盛土等規制法": ("336AC0000000191", ""), "水道法": ("332AC0000000177", CHECKED), "水道法施行令": ("332CO0000000336", CHECKED),
    "下水道法": ("333AC0000000079", CHECKED), "下水道法施行令": ("334CO0000000147", CHECKED),
    "ガス事業法": ("329AC0000000051", CHECKED), "液化石油ガス法": ("342AC0000000149", CHECKED), "高圧ガス保安法施行令": ("409CO0000000020", CHECKED),
    "駐車場法": ("332AC0000000106", CHECKED), "自転車法": ("355AC1000000087", CHECKED),
    "屋外広告物法": ("324AC0000000189", CHECKED), "港湾法": ("325AC0000000218", CHECKED), "特定都市河川浸水被害対策法": ("415AC0000000077", ""),
    "建設業法": ("324AC0000000100", CHECKED), "住宅品質確保法": ("411AC0000000081", CHECKED), "長期優良住宅法": ("420AC0000000087", CHECKED),
    "住宅瑕疵担保履行法": ("419AC0000000066", CHECKED), "電気事業法": ("339AC0000000170", CHECKED),
    "建築物衛生法": ("345AC1000000020", CHECKED), "建築物衛生法施行令": ("345CO0000000304", CHECKED),
}


def _labels(R, *systems):
    for s in systems:
        for rt in R.routes.get(s, []):
            for a, b, lab in rt.segments:
                yield a, b, lab


def drain_spacing(R):
    """屋外の汚水管で、桝と桝の間が管径の120倍（下水道法施行令8条8号）を超える区間 [(m, 上限m)]。

    床下の横主管（冷ケース）は桝でなく床の掃除口で受けるので数えない。"""
    out = []
    pits = [k for k, v in R.sources.items() if any("桝" in n or "ポンプ槽" in n or "浄化槽" in n for n in v)]
    for rt in R.routes.get("D", []):
        if rt.terminals:              # 屋外の主管だけ（室内の系統は器具を持つ）
            continue
        for a, b, lab in rt.segments:
            m = re.search(r"(\d+)A", lab)
            if "圧送" in lab or "床下" in lab or not (m or "接続" in lab):
                continue
            size = int(m.group(1)) if m else rules.PERIM_MIN
            L = math.dist(a, b)
            if L < 1:
                continue
            ts = [0.0, 1.0]
            for p in pits:
                t = ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / L ** 2
                if 0 < t < 1 and math.dist(p, (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))) < 100:
                    ts.append(t)
            ts.sort()
            gap = max(v - u for u, v in zip(ts, ts[1:])) * L / 1000
            lim = size * 120 / 1000
            if gap > lim + 0.05:
                out.append((gap, lim))
    return out


def run(R, cond):
    """[(法令と条, 基準, この建物・この図, 判定)]"""
    C = []
    add = lambda *a: C.append(a)
    A = cond.total_area or 0
    chk = {b: (c, d) for _, b, c, d in getattr(R, "checks", None) or []}
    take = lambda k: chk.get(k, ("図に入っていない", ASK))
    fp = cond.structure == "fireproof"
    new = not cond.renovation
    has_sp = bool(R.routes.get("SP"))
    # ---- 1. 建築基準法ほか
    if "売場の外気（1人毎時30m³の指標）" in chk:
        t, d = chk["売場の外気（1人毎時30m³の指標）"]
        add("建築基準法施行令 20条の2", "居室の換気 V＝20Af/N（Nは10まで）。指標は1人30m³/h", t, d)
    else:
        add("建築基準法施行令 20条の2", "居室の換気 V＝20Af/N（Nは10まで）", "計算書「2」の表を見る", ASK)
    za = getattr(cond, "fire_zone_areas", None) or {}
    if fp or cond.structure == "quasi":
        lim = 3000 if has_sp else 1500
        if za:
            k, v = max(za.items(), key=lambda q: q[1])
            add("建築基準法施行令 112条1項", "1,500㎡以内ごとに防火区画。自動式のスプリンクラーのある部分は面積の1/2を除ける", f"最大は区画{k} {v:,.0f}㎡ / 上限 {lim:,}㎡"
                + ("。ヘッドの間隔が法に合うことが、この緩和の前提" if has_sp else ""), OK if v <= lim else NG)
        else:
            add("建築基準法施行令 112条1項", "1,500㎡以内ごとに防火区画（自動式のスプリンクラーのある部分は面積の1/2を除ける）", "区画の面積が条件に入っていない（fire_zone_areas）", ASK)
    if "防火区画の貫通" in chk:
        add("建築基準法施行令 112条20項・21項", "管のすき間は不燃材料で埋める。ダクトは煙・熱で閉まる防火設備", *chk["防火区画の貫通"])
    add("建築基準法施行令 126条の2", "物販店舗は500㎡を超えると排煙設備。全館避難安全検証法で確かめた建物は適用しない（129条の2）",
        "全館避難安全検証法で確かめた建物" if cond.evac_verified else "判定は計算書「1」", OK if cond.evac_verified else ASK)
    if A > 3000 or cond.floors_above >= 3:
        add("建築基準法施行令 129条の2の4 1項6号", "延べ3,000㎡超などは、風道を不燃材料で造る", f"延べ {A:,.0f}㎡。ダクトは亜鉛鉄板とする", OK)
    add("建築基準法施行令 129条の2の4 2項", "飲料水の管をほかの管と直結しない。水槽・流しは逆流を防ぐ", "吐水口空間・逆止弁は器具の施工図で決まる", ASK)
    big = cond.floors_above >= 3 and A > 5000
    add("建築士法 20条の3", "階数3以上で5,000㎡超は、設備設計一級建築士の関与", f"{cond.floors_above}階・{A:,.0f}㎡", ASK if big else OUT)
    add("建築物省エネ法 10条", "新築・増改築は省エネ基準に適合させる", "空調・換気・照明・給湯の省エネ計算は別に行う", ASK)
    shop = cond.fire_use.startswith("4")
    if shop and A >= 2000:
        ok = any(re.search("福祉|多目的|車椅子|バリアフリー", r.name or "") for r in R.plan.rooms)
        add("バリアフリー法施行令 9条・14条", "店舗2,000㎡以上は対象。車椅子の便房、受け口35cm以下の小便器を1つ以上",
            ("車椅子の便房あり" if ok else "車椅子の便房が図で見つからない") + "。小便器の受け口の高さは器具表で確認", ASK if ok else NG)
    else:
        add("バリアフリー法施行令 9条・14条", "店舗などは2,000㎡以上が対象", f"延べ {A:,.0f}㎡。条例で小さくしている自治体がある", ASK)
    add("耐震改修促進法 14条", "古い耐震基準の建物の診断・改修", "新築" if new else "建てた年を確認", OUT if new else ASK)
    if cond.septic:
        add("浄化槽法 3条", "下水道で処理しないし尿は浄化槽で処理してから放流", "合併浄化槽へ流す", OK)
    else:
        add("浄化槽法 3条", "下水道で処理する場合を除き、浄化槽で処理", "公共下水道へ流す", OUT)
    # ---- 2. 建築基準関係規定
    s = f"敷地 {cond.site_area:,.0f}㎡" if cond.site_area else "敷地面積が条件に入っていない"
    add("都市計画法 29条", "開発行為は許可が要る（規模は区域による）", s + (f"、{cond.zoning}" if cond.zoning else "") + "。許可の内容と排水計画を合わせる", ASK)
    if has_sp:
        lim = rules.sp_distance(cond.structure, cond.hs_sprinkler, cond.sp_radius)
        t, d = take("ヘッドの散水が届かない所（0.3m²以上）")
        add("消防法施行令 12条2項2号・施行規則 13条の2", "ヘッドまでの水平距離。高感度型は R＝X・r（耐火 X＝1、それ以外 0.9）", f"{lim:g}m で配置。届かない所: {t}", d)
        r = cond.sp_radius or (rules.SP_HS_RADIUS if cond.hs_sprinkler else 0)
        n = modes.sp_heads(cond)
        add("消防法施行規則 13条の6 1項", "水源はヘッドの個数×1.6m³。(4)項は15個、有効散水半径2.6mで12個、2.8mで11個", f"{n}個、{n * 1.6:.1f}m³", OK)
        bare = [r_.name for r_ in R.plan.rooms if re.search("冷蔵|冷凍|PC保管", r_.name or "") and
                not any(t_.room_id == r_.id and t_.label == "SPヘッド" for rt in R.routes["SP"] for t_ in rt.terminals)]
        if bare:
            add("消防法施行規則 13条3項", "ヘッドを省ける場所は便所・機械室など。冷蔵庫・冷凍庫は書かれていない",
                f"ヘッドのない冷蔵庫など {len(bare)}室。補助散水栓で補い、所轄消防の了解（施行令32条の特例など）をとる", ASK)
        w = [int(m.group(1)) for _, _, lab in _labels(R, "OA", "EA", "SE") for m in [re.search(r"(\d+)[x×](\d+)", lab)] if m]
        if w:
            add("消防法施行規則 13条の2 4項", "幅・奥行が1.2mを超えるダクトは、下面にもヘッド", f"ダクトの最大の幅 {max(w):,}mm", OK if max(w) <= 1200 else NG)
        t, d = take("ヘッドのない室に補助散水栓が届くか（水平距離15m）")
        add("消防法施行規則 13条の6 4項", "補助散水栓はホース接続口まで水平距離15m以下", t, d)
        add("消防法施行規則 14条1項", "末端試験弁は系統ごとに、圧力が最も低い所へ。送水口は地盤から0.5〜1.0m。制御弁は床から0.8〜1.5m",
            "系統の最も遠い枝に末端試験弁。高さは施工図で指定する", ASK)
    ex = getattr(R, "extinguishers", None)
    if ex:
        k = 2 if fp and cond.interior_finish else 1
        base = 50 if cond.fire_use in ("1イ", "2イ") else 100 if cond.fire_use in ("1ロ", "3ロ", "4", "5イ", "5ロ", "6イ", "6ロ", "6ハ", "9イ", "12イ", "13イ", "14") else \
            200 if cond.fire_use in ("7", "8", "10", "11", "15") else 0
        if base:
            need = math.ceil(A / (base * k))
            add("消防法施行規則 6条", "能力単位は面積÷100㎡（耐火で内装が難燃なら200㎡）以上。歩行距離20m以下", f"{len(ex)}本×3単位＝{len(ex) * 3} / 必要 {need}", OK if len(ex) * 3 >= need else NG)
        else:
            add("消防法施行規則 6条", "能力単位は面積から決まる。歩行距離20m以下", f"{len(ex)}本。必要な能力単位は手計算で確認", ASK)
    wc = getattr(cond, "window_check", None)
    if wc:
        a, b = wc
        need = a / 30
        add("消防法施行規則 5条の5", "有効な開口部が床面積の1/30を超えないと無窓階", f"開口 {b:,.2f}㎡ / 必要 {need:,.2f}㎡（余裕 {b - need:,.2f}㎡）",
            NG if b <= need else ASK if b < need * 1.05 else OK)
    lim19 = 9000 if fp else 6000 if cond.structure == "quasi" else 3000
    a12 = A / max(cond.floors_above, 1) * min(cond.floors_above, 2)
    add("消防法施行令 19条", f"屋外消火栓: 1・2階の床面積 {lim19:,}㎡以上", f"{a12:,.0f}㎡", OUT if a12 < lim19 else OK if has_sp else ASK)
    lim27 = 15000 if fp else 10000 if cond.structure == "quasi" else 5000
    if cond.site_area:
        hit = cond.site_area >= 20000 and a12 >= lim27
        add("消防法施行令 27条", f"消防用水: 敷地20,000㎡以上で、床面積 {lim27:,}㎡以上", f"敷地 {cond.site_area:,.0f}㎡、床 {a12:,.0f}㎡", ASK if hit else OUT)
    else:
        add("消防法施行令 27条", f"消防用水: 敷地20,000㎡以上で、床面積 {lim27:,}㎡以上", "敷地面積が条件に入っていない", ASK if a12 >= lim27 else OUT)
    add("宅地造成及び特定盛土等規制法", "規制区域の盛土・切土は許可が要る", "区域と盛土の高さは開発の設計者に確認", ASK)
    add("水道法施行令 6条", "取付口は他の取付口から30cm以上。ポンプに直結しない。他の管につながない", "取付口の位置は水道局との協議で決まる", ASK)
    if not cond.septic:
        bad = drain_spacing(R)
        sl = [int(m.group(2)) / float(m.group(1)) for _, _, lab in _labels(R, "D") for m in [re.search(r"([\d.]+)/(\d+)", lab)] if m]
        # 1/100 より緩いのは「やむを得ない場合」だけ。何が当たるかは条文にないので、○ にも × にもせず、理由を付けて下水道の担当に確かめる。法令順守版では使わない
        chosen = (0 < (getattr(cond, "outdoor_drain_slope", 0) or 0) < 0.01 or getattr(R, "sewer_gentle", False) or getattr(R, "case_gentle", None)) \
            and getattr(cond, "drawing_mode", "") != "law"
        loose = sl and max(sl) > 100.001
        add("下水道法施行令 8条5号", "排水管の勾配は1/100以上（やむを得ない場合を除く）", (f"汚水管の最も緩い勾配 1/{max(sl):.0f}" if sl else "勾配の記載なし")
            + ("。1/100 では公共桝の深さに届かないなど、やむを得ない理由を示して下水道の担当に確認する" if loose and chosen else ""),
            ASK if not sl or loose and chosen else NG if loose else OK)
        add("下水道法施行令 8条8号", "桝は、管径の120倍以内ごと・曲がり・勾配の変わる所", "桝の間が長すぎる区間: " + (
            "・".join(f"{g:.0f}m（上限{l:.0f}m）" for g, l in bad) if bad else "なし"), NG if bad else OK)
        add("下水道法施行令 8条6号", "管の内径は、公共下水道の管理者の条例で決まる", "市の条例・排水設備の基準で確認", ASK)
    gas = getattr(cond, "gas_supply", "")
    g = {"none": "ガスを使わない", "city": "都市ガス", "lpg": "液化石油ガス"}.get(gas, "ガスの有無が条件に入っていない")
    add("ガス事業法 162条", "消費機器は技術上の基準に合わせる", g, OUT if gas in ("none", "lpg") else ASK)
    add("液化石油ガス法 2条", "LPガスの設備と消費機器の基準", g, OUT if gas in ("none", "city") else ASK)
    add("高圧ガス保安法施行令 2条・4条", "冷凍能力3トン未満（冷媒の種類により5トン未満）は適用外。20トン以上などは届出・許可",
        "空調・冷凍機の冷凍能力（トン）と冷媒を機器表で確認", ASK)
    add("駐車場法 20条", "駐車場整備地区・商業系の地域などで、条例により駐車施設を義務づけ", (cond.zoning or "用途地域が条件に入っていない") + "。市の条例を確認", ASK)
    add("自転車法 5条4項", "スーパーなどに、条例で駐輪場を義務づけられる", "市の条例を確認", ASK)
    add("屋外広告物法 4条", "看板は県・市の条例で許可など", "設備図には関係しない。看板の設計者が確認", OUT)
    add("港湾法 40条", "臨港地区の建物の制限", "臨港地区かどうかを都市計画図で確認", ASK)
    add("特定都市河川浸水被害対策法", "指定流域で雨水のしみ込みを減らす工事は許可が要る", "流域の指定と雨水の流出抑制を確認", ASK)
    # ---- 3. 施工・住宅・設備
    add("建設業法 26条", "工事現場に主任技術者・監理技術者を置く", "施工会社が決まってから確認", ASK)
    home = cond.fire_use.startswith("5ロ")
    for k in ("住宅品質確保法 2条", "長期優良住宅法 2条", "住宅瑕疵担保履行法 2条"):
        add(k, "住宅が対象", "住宅を含む" if home else "住宅ではない", ASK if home else OUT)
    add("電気事業法 42条", "高圧で受電する建物は保安規程を届け出る", "受電方式は電気設備の設計で確認", ASK)
    if cond.fire_use in rules.BLDG_HYGIENE_USES and A >= rules.BLDG_HYGIENE_AREA:
        add("建築物衛生法 5条・施行令 1条・2条", "店舗など3,000㎡以上は特定建築物。使い始めて1か月以内に届出。CO₂は1,000ppm以下",
            f"延べ {A:,.0f}㎡で対象。外気は1人30m³/hで計画。届出は所有者が行う", ASK)
    else:
        add("建築物衛生法 5条・施行令 1条", "店舗など3,000㎡以上は特定建築物", f"延べ {A:,.0f}㎡", OUT)
    R.laws = C
    return C


def table(R):
    C = getattr(R, "laws", None)
    if not C:
        return []
    L = ["### 12. 法規の確認表", "",
         f"条文は [e-Gov 法令検索](https://laws.e-gov.go.jp/) で確かめています（数字を確かめた日 {CHECKED}）。条文は改正されるので、課題のたびに読み直します。"
         "「要確認」は、図だけでは決められない項目です。", "",
         "| 法令 | 条文の基準 | この建物・この図 | 判定 |", "|---|---|---|---|"]
    for law, std, here, d in C:
        nm = law.split(" ")[0].split("・")[0]
        L.append(f"| [{law}]({EGOV}{LAWS[nm][0]}) | {std} | {here} | {d} |")
    no = [k for k, v in LAWS.items() if not v[1]]
    L += ["", "条の本文をまだ e-Gov で読めていない法令: " + "・".join(no) + "。", ""]
    return L
