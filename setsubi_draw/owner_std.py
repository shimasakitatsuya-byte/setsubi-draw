"""施主標準（TRIAL店舗）。

練習課題の答え合わせ（草津矢橋・郡山八山田・宮田・名古屋秋葉の機械設備図）で分かった TRIAL の標準を、建物条件
owner_standard="trial" で最初から効くようにまとめたもの。同じずれを繰り返さないため、メモではなくここに置く。
"""
from __future__ import annotations

import math
import re

from . import rules

TRIAL = "trial"


def is_trial(cond) -> bool:
    return (getattr(cond, "owner_standard", "") or "").lower() == TRIAL


# ---- 小型店（延べ面積 3,000m2 未満）: 今宿 1,986m2 の答えで、おいらせ・花巻（約5,000m2）の値が合わなかった所だけ別の値にする
#      根拠は今宿の1店だけ。次の小型店の答えで確かめる
SMALL_STORE_M2 = 3000.0


def is_small(total_area) -> bool:
    return 0 < (total_area or 0) < SMALL_STORE_M2


# 小型店の値は、延べ面積の近い方の店に合わせる: 1 = 今宿 1,986m2（温暖地）、2 = 月寒 2,999.9m2（札幌、機械図 2019-10-03）。境目は2店の真ん中
SMALL_TIERS = ((1, 1985.78), (2, 2999.92))


def small_tier(total_area) -> int:
    """小型店の値の組（1 か 2）。小型店でなければ 0。"""
    return min(SMALL_TIERS, key=lambda t: abs(t[1] - total_area))[0] if is_small(total_area) else 0


# 小型店の売場の有圧換気扇: 売場m2×4（1人毎時20m3）を、1台 3,000m3/h までで割る。今宿 1,487m2 → 2台（答え 3,000×2）、月寒 1,906m2 → 3台（答え 2,710×3）
def small_shop_fans(area_m2):
    """(台数, 1台の風量 m3/h)"""
    n = max(1, math.ceil(area_m2 * 4 / SHOP_EA_SMALL_M3H))
    q = math.ceil(area_m2 * 4 / n / 10) * 10
    return n, max(q, SHOP_EA_SMALL2_M3H) if n == 3 else q


# 延べ約3,000m2 の寒冷地の小型店の換気機器表は、月寒（機械-13）と札幌屯田（機械-12）で全部同じ風量だった。室の面積が違っても
#   （男子便所 15.4m2 と 11.9m2、事務室 38.2m2 と 21.3m2、休憩室 52.0m2 と 32.0m2）同じ値なので、回数や面積の係数ではなく、この値を使う。
#   1人毎時30m3 の指標の量が上回る室は、その量にする（月寒の休憩室 130 → 160）
SMALL2_VENT = (("客用トイレ(男)", 370), ("客用トイレ(女)", 420), ("便房", 160), ("福祉", 160), ("生ごみ", 330), ("生ゴミ", 330),
               ("休憩", 130), ("事務", 120), ("青果", 310), ("鮮魚", 320), ("寿司", 140), ("精肉", 270), ("惣菜", 310))
SHOP_EA_SMALL2_M3H = 2710        # 売場の有圧換気扇（同じ2店とも 2,710×3）


def small2_vent(name: str):
    """延べ約3,000m2 の小型店の、天井換気扇の風量 [m3/h]（フードは別）。表にない室は None。"""
    n = (name or "").replace("（", "(").replace("）", ")")
    return None if any(k in n for k in ("前", "テナント", "冷蔵", "冷凍")) else next((q for k, q in SMALL2_VENT if k in n), None)


# 意匠図が2019年の寒冷地の店で、売場の給気口が建物の排気の全部（天井内の換気扇の分も）を受ける店の数: 月寒 2,690×6、十和田東の制気口リスト 3,030（排気の合計÷6）
#   札幌屯田も 2,690×6（意匠図 2018-11-13）。十和田東の平面図の数は12か所なので、小型店だけに使う
SMALL_COLD_INLETS = 6


def is_warm_large(cond) -> bool:
    """TRIAL の温暖地の大きい店（名古屋秋葉・上熊本・富田林・天理嘉幡）か。寒冷地と小型店は別の値を使う。"""
    return is_trial(cond) and not getattr(cond, "cold_region", False) and not is_small(getattr(cond, "total_area", 0))


# 寒冷地の大きい店の売場の換気と空調は、意匠図の時期で2つに分かれる（4店からの推定。地域や周波数の決まりではない）
#   2019年までの意匠図: 滝沢（岩手・50Hz、意匠図 2019-09-30 まで・機械図 2020-01-29）は、温暖地の大きい店と同じ式で合う
#     排気扇 2,720×6（売場m2×4÷6、意匠図の印6台のまま）、給気口5か所は排気扇と同じ端の壁、客用トイレ 430（10回/h）、売場の空調17組（0.105kW/m2）
#   2020年からの意匠図: 苫小牧錦岡（2020-05-13）・花巻（2020-07）・おいらせ（2021-04）は排気扇2台、客用トイレ 15.7回/h
#   間の時期の十和田東（青森・50Hz、意匠図 2019-11-27 まで）は、排気扇だけ2台（3,410×2）で、客用トイレ 430（10回/h）と喫煙室 1,000 は滝沢と同じ
#     → 排気扇の台数と、客用トイレ・喫煙室の風量は、境目を別にする。どちらの境目も1店ずつの根拠
#   建物条件 design_date がなければ、店の数の多い2020年からの値を使い、日付を確かめるよう知らせる
COLD_EARLY_UNTIL = "2020-01-01"          # 客用トイレ・喫煙室・売場の空調の組数
COLD_SIX_FANS_UNTIL = "2019-11-01"       # 売場の排気扇の台数と給気口


def is_cold_large(cond) -> bool:
    return is_trial(cond) and bool(getattr(cond, "cold_region", False)) and not is_small(getattr(cond, "total_area", 0))


def is_cold_early(cond) -> bool:
    """TRIAL の寒冷地の大きい店のうち、意匠図が2019年までの店（滝沢・十和田東）か。客用トイレ・喫煙室・売場の空調の組数を、2020年からの店と変える。"""
    d = str(getattr(cond, "design_date", "") or "")
    return is_cold_large(cond) and bool(d) and d < COLD_EARLY_UNTIL


def is_cold_six_fans(cond) -> bool:
    """TRIAL の寒冷地の大きい店のうち、売場の排気扇を2台にまとめず、温暖地の大きい店と同じ式にする店（滝沢）か。"""
    return is_cold_early(cond) and str(cond.design_date) < COLD_SIX_FANS_UNTIL


# 寒冷地の大きい店の青果作業室の空調 [kW]（花巻・おいらせ・苫小牧錦岡・滝沢の4店とも 12.5。面積の係数だけだと 52.9m2 の滝沢が 10 になる）
AC_SEIKA_COLD = 12.5
# 温暖地の大きい店の青果作業室の空調の下限 [kW]: 機器表のある店は全部 10kW 以上で、いちばん狭い岐南八剣（34.8m2）も 10kW（面積の係数だけだと 7.1）。40m2 未満は1店だけの根拠
AC_SEIKA_WARM_MIN = 10.0
# 屋外の排水管の凍結深度 [m]: 建物条件が給水の深さ（frost_depth）だけのとき、排水まで同じ深さにすると起点が深くなりすぎる。
#   図の注記は 滝沢 0.5（機械-04）と 0.3（機械-03）、郡山八山田 0.3、おいらせ 0.3。深い方の 0.5 を使う。
#   汚水の起点の答えも 滝沢 GL-0.59m、苫小牧錦岡 GL-0.45m と浅い
COLD_DRAIN_DEPTH = 0.5


def work_ceiling_ea(warm: bool) -> int:
    """作業室の天井内の有圧換気扇1台の風量 [m3/h]。"""
    return WORK_CEILING_EA_WARM if warm else WORK_CEILING_EA


# ---- 冷ケース排水: 売場内の1次側は別途工事。設備工事は立上り（VP65A キャップ止め FL+100）まで
#      （草津矢橋 竣工図・郡山八山田 機械-04 ※1・※2「冷ケースの立上り配管は、すべてVP65Aキャップ止め（FL+100）（40ヶ所）」）
CASE_RISER_LABEL = "冷ケース排水立上り VP65A キャップ止め FL+100（売場内の1次側は別途工事）"

# ---- SP（郡山八山田 機械-12: 978個を室ごとに照合）
#   設けない: プレファブ冷蔵・冷凍庫（寒冷地でも）、PC保管庫、生ごみ庫（補助散水栓で包含）
#   設ける  : 便所・便房、ポンプ室
#   生ごみ庫と日配の冷蔵・冷凍庫: 郡山にはないが、新しい3店（苫小牧錦岡・富田林・天理嘉幡）は生ごみ庫に2個、富田林・天理嘉幡は
#   日配の冷蔵庫と冷凍庫に1個ずつある → 新しい店に合わせて設ける
SP_SKIP_NAMES = ("PC保管庫",)
SP_COLD_NAMES = ("日配",)
SP_SKIP_USES = ("cold",)
SP_FORCE_NAMES = ("トイレ", "便所", "便房", "ポンプ室")
#   売場も柱の通り芯に合わせてスパンを等分する（配管を屋根の梁に沿わせるため）。スパン 7.5m なら
#   r=2.6 で 2.5m×3.75m（名古屋秋葉 614個）、r=2.8 で 3.75m×3.75m（宮田 392個。対角5.30m ≦ 5.6m）

# ---- 換気: TRIAL の機器表の実績値 [m3/h]（郡山八山田 機械-19・草津矢橋 竣工図）。慣用の換気回数より優先。
#   (室名に含む語, 排気, 給気, 備考)  先に一致したものを使う
VENT = [
    ("喫煙", 900, 0, "FE 消音型の排気ファン"),
    ("客用トイレ(女)", 500, 0, "天井換気扇"),
    ("客用トイレ（女）", 500, 0, "天井換気扇"),
    ("客用トイレ", 400, 0, "天井換気扇"),
    ("福祉", 200, 0, "天井換気扇"),
    ("便房", 200, 0, "天井換気扇"),
    ("従業員トイレ", 250, 0, "天井換気扇"),
    ("トイレ", 250, 0, "天井換気扇"),
    ("生ごみ", 400, 0, "天井換気扇"),
    ("ゴミ", 400, 0, "天井換気扇"),
    ("仮置", 350, 0, "天井換気扇"),
    ("什器", 150, 0, "天井換気扇"),
]
# 換気扇の風量は「室の容積（床面積×天井高）× 回数」で決まっている（名古屋秋葉・上熊本・おいらせの機器表と室の面積・天井高から逆算）。
#   従業員トイレ・便房: 上熊本 10.0/10.0/9.9、おいらせ 10.3/10.5/10.4、秋葉の便房 9.5 → 10回
#   客用トイレ: 秋葉 10、上熊本 12〜13、おいらせ 15.6〜15.7、花巻 15.7〜15.8 → 新しい2店が同じなので 15.7回。生ごみ庫: おいらせ 9.6 → 10回
#   作業室（フードのない一般換気）: おいらせ 3.0〜3.4、花巻 3.1〜3.3、上熊本 1.9〜2.8 → 3.1回
#   (室名に含む語, 回数)。天井高は仕上表の値。仕上表がなければ VENT_CH。VENT の固定値より優先する
VENT_ACH = (("客用トイレ", 15.7), ("福祉", 10), ("便房", 10), ("従業員トイレ", 10), ("生ごみ", 10), ("生ゴミ", 10))
VENT_ACH_SMALL = {"客用トイレ": 10}      # 今宿 男 260m3/h・女 320m3/h（10.0・12.7m2 × 2.5m）= 10.1〜10.4回
# 温暖地の大きい店は、寒冷地（おいらせ・花巻・苫小牧錦岡）と値が違う。
#   客用トイレ: 秋葉・今宿・天理嘉幡 10回（上熊本だけ 12〜13回）、喫煙室: 秋葉・富田林・天理嘉幡 800、天井内: 富田林・天理嘉幡 2,080
#   寒冷地の店は電源が50Hz、温暖地の店は60Hzなので、換気扇の能力の差は周波数による可能性がある（推定）。50Hzの温暖地（関東など）は答えがまだない
VENT_ACH_WARM = {"客用トイレ": 10}
SMOKING_WARM = 800
SMOKING_COLD_EARLY = 1000        # 意匠図が2019年までの寒冷地の店（滝沢・十和田東とも 1,000）。2020年からの3店は 900
# 温暖地の大きい店の天井換気扇は、床面積に次の係数を掛けて10単位で切り上げた値（11店の機器表から逆算。箕面森町の答え合わせ）。天井高の読取りには左右されない
#   作業室・テナント事務室 8.0: 箕面森町・御所・嬉野・橿原豊田・桜井粟殿・都農・日向日知屋・桂川土居・関片倉・須恵旅石・下関長府の63室のうち60室が同じ値
#   便所・便房・生ごみ庫 25（天井高2.5m×10回）: 28室のうち25室が同じ値。あとから届いた日南平野の機器表とも、作業室は5室全部が同じ
#   （室名に含む語, m3/h・m2）。先に一致したものを使う
VENT_M2_WARM = (("客用トイレ", 25.0), ("従業員トイレ", 25.0), ("便房", 25.0), ("福祉", 25.0), ("生ごみ", 25.0), ("生ゴミ", 25.0), ("テナント事務", 8.0))
VENT_M2_WORK_WARM = 8.0
VENT_FIX_WARM = (("授乳", 50),)      # 箕面森町・日向日知屋・都農・日南平野・三田とも 50m3/h
VENT_MIN_FREE_WARM = 130             # 便房の下限: 都農 4.6m2 も日向日知屋・箕面森町 5.0m2 も 130
# 喫煙室: 生ごみ庫が14m2未満の店は 1,000〜1,200（御所1,200・嬉野1,200・日南平野1,100・箕面森町1,000。須恵旅石だけ800）、それより広い店は800が多い（7店。橿原豊田・下関長府は1,000）。
#   理由は分かっていない（平面の型の違いとみられる）ので、機器表が届いたら確かめる
SMOKING_WARM_COMPACT = 1100
COMPACT_GARBAGE_M2 = 14.0


def m2_m3h(name: str, area_m2: float, workroom: bool = False):
    """温暖地の大きい店の天井換気扇の風量 [m3/h] と係数。対象外の室は None。"""
    n = name or ""
    if "前" in n:
        return None
    k = next((v for w, v in VENT_M2_WARM if w in n), VENT_M2_WORK_WARM if workroom and "検収" not in n else None)
    if k is None:
        return None
    q = math.ceil(round(area_m2 * k / 10, 6)) * 10
    return (max(q, VENT_MIN_FREE_WARM) if "便房" in n or "福祉" in n else q), k


def work_m3h(name: str, area_m2: float, h: float, warm: bool, small: int = 0):
    """作業室の一般換気 [m3/h] と、その根拠の文。"""
    if small == 2 and small2_vent(name):
        q = max(small2_vent(name), math.ceil(6 * area_m2 / 10) * 10)      # 下限は 1人毎時30m3・5m2/人
        return q, f"{q} m3/h（小型店の月寒・札幌屯田の機器表）"
    w = m2_m3h(name, area_m2, True) if warm else None
    if w:
        return w[0], f"{w[1]:g}m3/h・m2 × {area_m2:.1f}m2 = {w[0]} m3/h（温暖地の大きい店の機器表）"
    q = math.ceil(VENT_ACH_WORK * area_m2 * h / 10) * 10
    return q, f"{VENT_ACH_WORK}回/h × {area_m2:.1f}m2 × {h}m = {q} m3/h（おいらせ 機械-12・花巻 機械-13）"


#   意匠図のいちばん新しい日付で分けると、割れていた店がほぼ説明できる（間々田の答え合わせ）
#     2019年10月まで: 間々田・大町・箕面森町・橿原豊田 1,000、日南平野 1,100、山鹿・嬉野・千代田 1,200（8店とも 1,000 以上）
#       さらに地方で分けると、九州の5店は 1,200 が3店（山鹿・嬉野・千代田）、九州の外の3店は全部 1,000（千代田の答え合わせ。日南平野 1,100・敷戸 1,100・大町 1,000 は当たらない）
#     2019年11月から12月: 都農・関片倉・桜井粟殿 800、御所 1,200。2020年から: 天理嘉幡・桂川土居・須恵旅石・日向日知屋・富田林 800（5店とも）
WARM_EARLY_UNTIL = "2019-11-01"
#   いちばん古い時期（意匠図が2019年1月中旬まで）の店は、平面の型によらず 1,200: 岐南八剣（2018-09-12、生ごみ庫11.4m2）・養父（2018-09-27、10.4m2）・新唐津（2019-01-10）・伊勢（2019-01-16、18.4m2）。
#     玉津（2018-10-09）の 1,000 だけ合わない。次の雲南加茂（2019-01-29）は 1,100
SMOKING_WARM_FIRST = 1200
SMOKING_WARM_FIRST_UNTIL = "2019-01-17"
SMOKING_WARM_EARLY = 1000
SMOKING_KYUSHU_EARLY = 1200
#       九州の外でも、生ごみ庫が14m2未満の平面の型の2店は箕面森町 1,000・雲南加茂 1,100 で割れる。同じ型の6店（九州の4店を含む）は 1,000〜1,200 で真ん中が 1,100 なので、
#       入口の風速（0.2m/s 以上）に足りやすい 1,100 にする。18m2 の間々田・橿原豊田は 1,000 のまま


def is_warm_early(date) -> bool:
    """温暖地の大きい店で、意匠図のいちばん新しい日付 date が2019年10月までか。日付がなければ False（店の数の多い新しい方の値を使う）。"""
    return "" < str(date or "") < WARM_EARLY_UNTIL


# 温暖地の大きい店の売場の排気扇は、意匠図の古い2店だけ、客用トイレ・便房の排気の分も入れた風量になっている:
#   玉津（2018-10-09）3,010×6 ＝ (売場4,261m2×4＋960)÷6、新唐津（2019-01-10）3,320×5 ＝ (3,906m2×4＋950)÷5。給気口の合計は排気扇だけの合計と同じ（玉津 3,610×5、新唐津 2,770×6）
#   伊勢（2019-01-16）2,840×6 と雲南加茂（2019-01-29）2,810×6 からあとの店は、売場の面積の分だけ
#   養父（兵庫、2018-09-27）2,610×6 は玉津より古いのに、売場の面積の分だけ。足している2店はどちらも九州なので、所在地が九州の外なら足さない
SHOP_FANS_WC_UNTIL = "2019-01-16"


def shop_fans_take_wc(cond) -> bool:
    """売場の排気扇の風量に、客用トイレ・便房の排気の分を足す店か。"""
    return is_warm_large(cond) and "" < str(getattr(cond, "design_date", "") or "") < SHOP_FANS_WC_UNTIL and (is_kyushu(cond) or not getattr(cond, "prefecture", ""))


# 九州の外の、意匠図がいちばん古い3店: 養父（2018-09-27）と伊勢（2019-01-16）は 精肉 12.5kW（52.1・48.4m2）・寿司 3.6kW（15.5・17.2m2）、岐南八剣（2018-09-12）は 精肉44.6m2 10kW・寿司17.7m2 4.0kW → 面積の境を付ける。
#   次に古い雲南加茂（2019-01-29）は 10kW・4.0kW。同じころの九州の2店（玉津・新唐津）は 精肉が2店とも 10kW なので、九州には当てない
OLD_OUTSIDE_KYUSHU_UNTIL = "2019-01-17"
AC_OLD = (("精肉", 46.0, 99.0, 12.5), ("寿司", 0.0, 17.5, 3.6))      # (室, この面積以上 [m2], この面積未満 [m2], 能力 [kW])


def is_old_outside_kyushu(date, kyushu: bool) -> bool:
    return not kyushu and "" < str(date or "") < OLD_OUTSIDE_KYUSHU_UNTIL


def smoking_warm(rooms, date="", kyushu=False) -> int:
    """温暖地の大きい店の喫煙室の排気 [m3/h]。date は建物条件 design_date、kyushu は九州の店か（is_kyushu）。"""
    a = [r.area_m2 for r in rooms or [] if re.search("生(ごみ|ゴミ)", r.name or "")]
    compact = bool(a) and max(a) < COMPACT_GARBAGE_M2
    if "" < str(date or "") < SMOKING_WARM_FIRST_UNTIL:
        return SMOKING_WARM_FIRST
    if is_warm_early(date):
        return SMOKING_KYUSHU_EARLY if kyushu else SMOKING_WARM_COMPACT if compact else SMOKING_WARM_EARLY
    if compact and not str(date or "") >= "2020":
        return SMOKING_WARM_COMPACT
    return SMOKING_WARM


# 意匠図が2019年10月までで延べ面積が5,500m2未満の温暖地の大きい店（箕面森町5,148m2・千代田5,356m2・間々田5,455m2・雲南加茂5,484m2・嬉野5,490m2）は、倉庫の外壁の給気口が5店とも3か所、
#   作業室の天井内の換気扇が2台（間々田だけ3台）。それより広い店は、給気口4か所（日南平野・橿原豊田。山鹿は3か所、大町は6か所）、換気扇3台（日南平野・橿原豊田・大町。山鹿は2台）が多い。
#   はじめは倉庫の面積500m2未満で分けていたが、倉庫663m2の千代田も3か所だったので、延べ面積に改めた。御所（5,006m2、2019年12月）は3か所・3台
EARLY_COMPACT_M2 = 5500.0
STORE_INLET_FEW = 3
# 意匠図が2019年7月までの店は、延べ面積が5,500m2以上でも3か所が多い: 玉津5,627m2・伊勢5,634m2・三田5,681m2・山鹿5,735m2（5,500m2未満の雲南加茂・敷戸・間々田・千代田も3か所）。
#   大町（2019-05、5,736m2）と新唐津（2019-01）の6か所だけ合わない。8月からは橿原豊田・日南平野が4か所なので、上の面積の決まりのままにする
STORE_INLET_FEW_UNTIL = "2019-08"
WORK_CEILING_FEW = 2
WORK_CEILING_SPAN = (12.5, 18.0, 15.0)      # 2台の店の、2台の間隔の範囲と目安 [m]（7店の答え 12.9〜17.8）
WORK_CEILING_FRONT = 8.0              # 1台目は、側面の外壁のいちばん正面寄りからこの範囲に置く [m]


def is_early_compact(total_m2, date) -> bool:
    return is_warm_early(date) and 0 < (total_m2 or 0) < EARLY_COMPACT_M2


def store_inlet_n(total_m2: float, date, usual: int) -> int:
    """倉庫の外壁の給気口の数。total_m2 は延べ面積。"""
    return STORE_INLET_FEW if is_early_compact(total_m2, date) or "" < str(date or "") < STORE_INLET_FEW_UNTIL else usual


def work_ceiling_n(cond) -> int:
    """作業室の天井内の換気扇の台数。"""
    return WORK_CEILING_FEW if is_warm_large(cond) and is_early_compact(getattr(cond, "total_area", 0), getattr(cond, "design_date", "")) else WORK_CEILING_N


# 2台の店の風量は、作業室まわり（作業室・冷蔵庫・通路・生ごみ庫）の面積の合計で決まる: 嬉野 2,180×2・箕面森町 2,390×2・千代田 2,080×2・敷戸 1,460×2 は
#   面積あたりの合計が 7.9〜9.2m3/h・m2（平均 8.3 前後）で、どの店も1割以内に入る。間々田（2,000×3）と、雲南加茂（2,750×2＝10.7m3/h・m2。計算の2割増し）は合わない。
#   山鹿 2,700×2・三田 2,550×2 も多めなので、機種を決めるときは余裕のある物を選ぶ
WORK_CEILING_M3H_M2 = 8.3
# 意匠図が2019年1月までの店は、台数が2台でも3台でも、合計が作業室まわりの面積 × 10.5m3/h にそろう（岐南八剣の答え合わせ）:
#   岐南八剣 2,080×2 ＝10.3、養父 1,305×2＋2,200 ＝10.8、玉津 2,720×2 ＝10.6、新唐津 2,130×3 ＝10.7、伊勢 1,860×3 ＝10.1、雲南加茂 2,750×2 ＝10.7（6店とも5%以内）。
#   台数は面積の決まりのまま（玉津だけ、式の3台に対して2台）。2019年3月からの店は上の決まり（7.9〜12.1 で割れる）
WORK_CEILING_M3H_M2_FIRST = 10.5
WORK_CEILING_FIRST_UNTIL = "2019-02"
WORK_BACK_ROOMS = "作業室|冷蔵|冷凍|通路|段ボール|テナント|生ごみ|生ゴミ"


def work_ceiling(cond, rooms, warm: bool) -> tuple:
    """作業室の天井内の有圧換気扇の (台数, 1台の風量 [m3/h])。台数は、図面に印がある店（建物条件 work_ceiling_fans）はその数。小型店は使わない。"""
    n = work_ceiling_n(cond) if cond is not None else WORK_CEILING_N
    back = sum(r.area_m2 for r in rooms or [] if re.search(WORK_BACK_ROOMS, r.name or ""))
    given = len(getattr(cond, "work_ceiling_fans", None) or [])
    if warm and back and cond is not None and is_warm_large(cond) and "" < str(getattr(cond, "design_date", "") or "") < WORK_CEILING_FIRST_UNTIL:
        return given or n, math.ceil(round(back * WORK_CEILING_M3H_M2_FIRST / (given or n) / 10, 6)) * 10
    if n == WORK_CEILING_FEW and back and given in (0, n):
        return n, math.ceil(back * WORK_CEILING_M3H_M2 / n / 10) * 10
    return given or n, work_ceiling_ea(warm)


BARRIER_FREE_MIN_WARM = 160      # 便房の下限 [m3/h]（天理嘉幡・関片倉とも 6.24m2 で 160。回数だけだと 130 になる）
BARRIER_FREE_SMALL = (5.1, 130)  # (この面積未満 [m2], 下限 [m3/h]): 日向日知屋 5.0m2・都農 4.6m2 は 130。富田林 5.2m2 と 6.2m2 前後の7店は 160


def barrier_free_min(area_m2: float) -> int:
    return BARRIER_FREE_SMALL[1] if area_m2 < BARRIER_FREE_SMALL[0] else BARRIER_FREE_MIN_WARM


# 受水槽のある店（橿原豊田・嬉野の機器表と衛生設備図が同じ値）
TANK_NOTE = (f"量水器から屋外の受水槽までの引込みは {rules.TANK_INTAKE}A としました（TRIAL の橿原豊田・嬉野の設備図は、どちらも本管100Aから30A。受水槽から建物へは50A）。"
             "2店とも受水槽は FRP製 有効18.0m³（3,000×3,000×2,500H）、加圧給水ポンプは 40φ×230L/分×50m×2.2kW×2台（並列交互）、量水器は30mm と 40mm です。"
             "配置図にこれより太い口径（嬉野の A-09 は50）が書かれているときは、受水槽までの管か建物までの管かを確かめ、1日の使用水量と水道の事業者の基準で決めてください（要確認）。")

VENT_ACH_WORK = 3.1
VENT_CH = 2.4
# 事務室・休憩室は床面積あたりの風量 [m3/h・m2]。おいらせ・花巻の機器表が同じ値（休憩 220・事務 190・テナント事務 70 m3/h）で、面積から逆算した
#   休憩 220÷53.9／54.2、事務 190÷35.5／37.0、テナント事務 70÷7.6。令20条の2（20m3/h・人、10m2/人 = 2.0）と
#   1人毎時30m3 の指標（10m2/人 = 3.0）は、どちらも上回る
VENT_RATE = (("テナント事務", 9.2), ("休憩", 4.08), ("事務", 5.25))
#   月寒（延べ約3,000m2 の小型店）は 事務 120÷38.2、休憩 130÷52.0 と少ない。1人毎時30m3（10m2/人）の指標を下回らない 3.0 にする（休憩室の答え 130 は指標の 156 に足りない）
#   札幌屯田は 事務 120÷21.3、休憩 130÷32.0 で、面積が違っても同じ風量 → 下限を SMALL2_VENT の値にする
VENT_RATE_SMALL2 = {"休憩": 3.0, "事務": 3.0}
VENT_RATE_N = 10.0
# 専用の換気扇を置かない室: おいらせ・花巻の機器表には、この室の換気扇がない（倉庫・通路とつながる開口か、扉のガラリ（建築工事）による）
#   草津矢橋・郡山八山田の機器表には 段ボール置場 200〜400・ポンプ室 250・風除室 400 があったので、店ごとに機器表で確かめる
VENT_NONE = ("段ボール", "風除", "ポンプ室", "常温室", "検収", "金庫", "掃除用具", "搬入口")   # 搬入口（月寒）は荷捌きと同じ扱いにした仮定


def rate_m3h(name: str, area_m2: float, small: int = 0):
    """床面積あたりで決める室の排気量 [m3/h] と係数。対象外の室は None。"""
    k = next(((VENT_RATE_SMALL2.get(w, v) if small == 2 else v) for w, v in VENT_RATE if w in (name or "")), None)
    low = small2_vent(name) or 0 if small == 2 else 0
    return None if k is None else (max(math.ceil(3 * area_m2 / 10) * 10, round(area_m2 * k / 10) * 10, low), k)


def ach_m3h(name: str, area_m2: float, ch: float | None, small: bool = False, warm: bool = False):
    """回数で決める室の排気量 [m3/h] と回数。対象外の室は None。"""
    t = VENT_ACH_SMALL if small else VENT_ACH_WARM if warm else {}
    k = next((t.get(w, v) for w, v in VENT_ACH if w in (name or "")), None)
    return None if k is None or "前" in (name or "") else (math.ceil(area_m2 * (ch or VENT_CH) * k / 10) * 10, k)


# 寿司作業室のフードは店による（郡山八山田 FEK-7 2,560m3/h はあり、草津矢橋・宮若宮田・ドリームホープ館はなし）
# → 標準値にせず、建物条件 sushi_hood_m3h で指定した店だけ付ける
# 倉庫（100m2以上）: 排気ではなく給気ファン FS。機器表の台数は 草津矢橋 800×5（442m2）、宮田 800×5、郡山八山田 850×7 と 800×4。
#   名古屋秋葉（495m2）は売場から 2,090×3 を送り 2,640 を排気。どの店も床面積 約100m2 に1台
STORE_FS_M3H = 800
STORE_FS_AREA = 100.0      # 給気ファン1台あたりの床面積の目安 [m2]
# 作業室の天井内の有圧換気扇（温度で運転）: 草津矢橋 1,000×4、郡山八山田 2,600×4、宮田 870×1、名古屋秋葉 480〜780×7、
#   おいらせ・花巻 1,920×3（FE-17）。新しい2店が同じなので 1,920×3台とする
#   吸込みは 倉庫の壁の制気口（600×600・1,920m3/h）→ 通路の天井内 の順にパスで通す（花巻 機械-15 制気口リスト）
WORK_CEILING_EA = 1920
WORK_CEILING_EA_WARM = 2080      # 温暖地の大きい店（富田林・天理嘉幡 2,080×3 FE-17。関片倉は天理嘉幡と同じ型番・同じ静圧で 2,540×3、倉庫からのパスは 2,000×3。
                                 # 桂川土居・須恵旅石 1,760、御所 1,790、桜井粟殿 2,000 と割れ、どの値にしても全体のずれは変わらないので、値は変えない）
WORK_CEILING_N = 3
WORK_CEILING_GRILLE = 600
WORK_CEILING_GRILLE_WARM = 850   # 温暖地の大きい店（富田林・関片倉 850×850×3）
#   小型店（今宿 機械-09 FE-13・14、サーモ運転）: 作業室に近い倉庫まわりの外壁に 1,490×2、離れたもう1つの倉庫の外壁に 1,000×1
WORK_CEILING_SMALL = (1490, 1000)
#   月寒（機械-13・14 FE-14、サーモ運転）は、作業室側の外壁に 2,490×2 だけ。制気口リストのパスは 1,930×2 で機器表と食い違う（機器表を採る）
#   札幌屯田（機械-12・14）も同じ 2,490×2 と 1,930×2。売場の給気口 2,690×6 は、2店とも 1,930×2 の方で数えた排気の合計 16,160÷6 と合う
WORK_CEILING_SMALL2 = (2490,)
WORK_CEILING_SMALL2_PASS = 1930
# 売場に換気扇・給気ファンがある店の倉庫: 外から入れず、売場の空気を送風機で倉庫へ送り、倉庫の壁の有圧扇で出す
#   （名古屋秋葉 2,090×3台を送り 2,640 を排気・495m2、上熊本 2,580×3台を送り 2,560 を排気・485m2）。残りは作業室・便所の排気へ回る
STORE_TRANSFER_M3H = 2300
STORE_TRANSFER_AREA = 170.0     # 送風機1台あたりの倉庫の面積 [m2]
STORE_TRANSFER_EA = 2600        # 倉庫の壁の有圧換気扇 [m3/h]
# 売場のエアー搬送ファン: 草津矢橋 1,450×5、郡山八山田 1,450×6、宮田 1,450×4、名古屋秋葉 1,100×4
AIR_MOVER_M3H = 1450
#   新しい店の答え: おいらせ 3,776m2・花巻 3,633m2・天理嘉幡 4,261m2 が4台、関片倉 3,808m2 が3台、上熊本 5,993m2 が4台、今宿 1,487m2 が2台、桂川土居 4,085m2・都農 4,206m2・橿原豊田 4,204m2・日向日知屋 4,260m2・日南平野 4,209m2 が5台、桜井粟殿・滝沢・嬉野 4,150m2・千代田 3,833m2 が3台。
#   温暖地の売場 4,000〜4,500m2 は8店のうち5店が5台なので、5台とする（合わないのは天理嘉幡4・嬉野3・三田2）。図には「台数は現場で調整」とある
AIR_MOVER_AREA = 1000.0    # 1台あたりの売場の面積 [m2]
AIR_MOVER_MIN = 3          # 売場 1,487m2 の今宿でも3台。札幌屯田（2,032m2）は0台だが、この1店だけなので3台のまま
AIR_MOVER_FEW = 3
AIR_MOVER_WARM = (4000.0, 4500.0, 5)      # 温暖地の店の売場の面積の範囲 [m2] と台数


def air_movers(area_m2, warm=False):
    """売場のエアー搬送ファンの台数。"""
    lo, hi, n = AIR_MOVER_WARM
    if warm and AIR_MOVER_MIN * AIR_MOVER_AREA <= area_m2 < lo:      # 関片倉 3,808m2・千代田 3,833m2・桜井粟殿 3,375m2 とも3台
        return AIR_MOVER_FEW
    return n if warm and lo <= area_m2 <= hi else max(AIR_MOVER_MIN, round(area_m2 / AIR_MOVER_AREA))


# 売場に排気扇がある店の給気口1か所の風量: 名古屋秋葉 2,810×6、上熊本 3,010×8、おいらせ 3,200×5。3店とも給気ファンではなく、
#   壁の給気口（フィルター・FD・ウェザーカバー付き）から、建物全体の排気で吸い込む
SHOP_OA_M3H = 3200
SHOP_OA_SMALL_M3H = 2250        # 小型店 今宿 2,250×3（制気口 600×600）


def shop_oa_height(ch):
    """売場の給気口の高さ。天井の低い店（今宿 CH3.99m）では FL+4,000 に付けられない。"""
    return f"天井高 {ch:g}m なので FL+3,000〜{int((ch - 0.3) * 10) * 100:,}・冷ケースの吹出しに風を当てない" if ch and ch < 4.8 else "FL+4,000以上"


# 給気口の合計 = 建物全体の排気 − 給気ファン（惣菜のフード）。おいらせ 16,000 に対し機器表の差引き 16,120、
#   花巻 16,000（3,200×5「OA（FE-1〜17、FEK-5用）」）に対し 16,000
# 売場の有圧換気扇: 秋葉 2,400×6、上熊本 3,850×4、おいらせ 2,160×2、花巻 2,100×2。台数は給気口との釣り合いで決める
SHOP_EA_MAX_M3H = 2400
SHOP_EA_SMALL_M3H = 3000        # 小型店 今宿 3,000×2（機械-09 FE-1）
# 惣菜のフードの給気は排気と同量（草津矢橋 OA 6,730 = FEK 6,380＋天井扇 350、名古屋秋葉 FS-1〜4 = FEK-1〜4）
SOZAI_MAKEUP_RATIO = 1.0
# 意匠図に書かれた換気扇の機種は、カタログの開放風量ではなく静圧 30〜50Pa での風量で見る
#   （名古屋秋葉: VD-23ZB10 570→410、VD-23Z9 600→290〜390、EWF-35DSA 3,000→2,400）
OPEN_AIR_CEILING = 0.7
OPEN_AIR_WALL = 0.8

# フードは1台ずつ別のファンと別のダクト（天理嘉幡・関片倉・東水巻）。ダクトの径は東水巻の換気図の5本と合う風速（1,370→250φ・1,490→250φ・1,090→250φ・1,710→300φ・390→200φ）。
#   径の根拠は東水巻の1店だけ（関片倉の惣菜は 350×350 で、もっと太い）。吐出口の間隔も東水巻
HOOD_DUCT_V = 8.5            # [m/s]
HOOD_DUCT_MIN = 200          # [mm]
# 温暖地の店の惣菜のフードは角ダクトで太い（箕面森町・関片倉・御所・橿原豊田・嬉野・都農・桂川土居・天理嘉幡の換気詳細図に 350×350 と 300×300。風速 約4m/s）。
#   箕面森町は 1,350 が 300×300、1,550〜1,750 が 350×350。鮮魚の 390 は 200φ のまま
HOOD_RECT = ((600, 0), (1400, 300), (2000, 350))     # (この風量以下 [m3/h], 1辺 [mm])。0 は丸ダクト
HOOD_OUTLET_PITCH = 600      # [mm]
VENT_OUTLET_PITCH = 600      # 横の外壁へまとめて出す排気口の間隔 [mm]（東水巻 600mm、関片倉 600〜800mm）

# ---- 給湯（局所式）: 電気温水器 14L 貯湯式を各作業室・サラダ・休憩室に1台、精肉・惣菜は瞬間式を追加
#   （郡山八山田 機械-02 EH-1 14L×12、EH-2 15kW 精肉、EH-3 20kW 惣菜。草津矢橋 6台）
EH_ROOMS = ("作業室", "サラダ", "休憩")
EH_COUNT = {"青果": 2, "鮮魚": 2, "寿司": 2, "惣菜": 2}      # 手洗器用と流し用（おいらせ 機械-02・給水の完成図 9台: 青果1・鮮魚2・寿司2・惣菜2・精肉1・休憩室1。
#   花巻 機械-02 11台: 青果2・鮮魚2・寿司2・刺身1・惣菜2・精肉1・休憩室1）
# 小型店は、図に温水器の描かれた作業室に1台ずつ（今宿 機械-02 EH-1 14L×3: 鮮魚・寿司・惣菜。青果にはない）
EH_SMALL = ("鮮魚", "寿司", "惣菜")       # 月寒は大きい店と同じ EH_COUNT で合う（14L×10台: 青果2・鮮魚2・寿司2・惣菜2・精肉1・休憩室1）
# 給湯の接続点が図面に描かれた店（kitchen_sheets の「温水器」）は、描かれた作業室と休憩室に1台ずつ（天理嘉幡 機械-02 14L×4: 鮮魚・寿司・惣菜・休憩室）
EH_DRAWN = "温水器"
EH_INSTANT = {"精肉": "電気湯沸器（瞬間式 15kW・3φ200V）", "惣菜": "電気湯沸器（瞬間式 20kW・3φ200V）"}

# ---- 器具: 作業室の台所流しは建築工事（器具表に載らない）。手洗器（自動水栓）は作業室ごとに1台
KITCHEN_SINK_NOTE = "作業室の流し台は建築工事（排水・給水の接続のみ本工事）"

# ---- 空調（別途工事）: 室ごとの空冷パッケージ（屋外機は室内機1組に1台）。寿司・生ごみ庫はルームエアコン、
#      惣菜はスポット冷房（冷房専用）。郡山八山田 機械-16（日立）
AC_NOTE = ("空調は別途工事。TRIAL標準では室ごとの空冷パッケージ（屋外機は室内機1組に1台、売場は 25kW 同時ツイン）。"
           "寿司作業室・生ごみ庫はルームエアコン、惣菜作業室はスポット冷房（冷房専用）。")
AC_NOTE_COLD = "暖房能力も機器表で確認（寒冷地）。"
AC_RAC_NAMES = ("寿司", "生ごみ")
# 室内機の形（図に書く）。壁掛は富田林・天理嘉幡・関片倉・東水巻、惣菜のスポットは郡山八山田・宮若宮田・関片倉・東水巻（名古屋秋葉・富田林・天理嘉幡などは天井カセット）
AC_KIND = (("寿司", "壁掛"), ("生ごみ", "壁掛"), ("生ゴミ", "壁掛"), ("惣菜", "スポット"))


def ac_kind(name: str) -> str:
    """TRIAL の室内機の形。天井カセットなら空文字。"""
    return next((k for w, k in AC_KIND if w in (name or "")), "")


# 作業室まわりの冷房能力 [kW/m2]（答えの機器表の能力÷面積。宮若宮田・名古屋秋葉・上熊本）
#   精肉 .20/.22/.21、青果 .15/.24/.21、鮮魚 .24/.26/.27（富田林 12.5kW/53.6m2＝.23 まで合うように .245）、惣菜 -/.26/.25（宮田はスポット冷房 .43）、休憩 .18/.19/.17、事務 -/.16/.26
#   休憩は .187: 岐南八剣 46.0m2 と滝沢 59.9m2 が 10kW、下関長府 40.0m2・敷戸 36.6m2・養父 36.4m2 が 7.1kW（.18 だと 46.0m2 が 7.1kW、.19 だと 59.9m2 が 12.5kW になる）
AC_KW_M2 = (("精肉", 0.21), ("青果", 0.21), ("鮮魚", 0.245), ("惣菜", 0.255), ("ベーカリー", 0.22), ("休憩", 0.187), ("ミーティング", 0.18),
            ("会議", 0.18), ("事務", 0.21))
AC_KW_FIX = (("寿司", 4.0), ("生ごみ", 5.6), ("生ゴミ", 5.6))     # ルームエアコン（寿司: 宮田・秋葉・上熊本 5.6kW、花巻 4.5kW、おいらせ・苫小牧錦岡 4.0kW。生ごみ庫: 新しい3店とも 5.6kW）
AC_MIN = (("惣菜", 14.0), ("休憩", 3.6), ("事務", 3.6))     # 惣菜は厨房用 14kW（おいらせ・花巻・今宿とも。今宿は35m2でも14kW）。店舗用の最小は 3.6kW（P40）
# 小型店の値（今宿 機械-07）: 作業室の小さい室はルームエアコン。倉庫にも置く（14kW/132m2・7.1kW/61m2 = 約0.11kW/m2。大きい店の答えにはない）
AC_KW_FIX_SMALL = (("寿司", 2.5), ("青果作業室", 2.2), ("生ごみ", 2.5), ("生ゴミ", 2.5))
AC_KW_M2_SMALL = (("倉庫", 0.11),)
# 延べ約3,000m2 の店（月寒 機械-10・札幌屯田 機械-10）: 精肉 7.1（44.5・33.1m2）、休憩 7.1（52.0・32.0m2）、生ごみ 2.5、常温室 2.2、鮮魚 10、惣菜 14 は2店とも同じ。倉庫にはない
#   事務 10/38.2m2 と 7.1/21.3m2、青果 7.1/34.5m2 と 10/38.2m2 は、面積の係数と下限で分ける。寿司 3.6/16.2m2 と 4.0/17.3m2 は AC_SUSHI の境目で合う
AC_KW_FIX_SMALL2 = (("精肉", 7.1), ("休憩", 7.1), ("生ごみ", 2.5), ("生ゴミ", 2.5), ("常温", 2.2))
AC_KW_M2_SMALL2 = (("青果", 0.235), ("事務", 0.26))
AC_OFFICE_SMALL2 = 7.1
AC_SEIKA_SHOP_SMALL2 = 14.0       # 売場（青果前）: 札幌屯田 14.0（冷房専用）。今宿と大きい店も 14.0 が多い。月寒だけ 12.5
# 売場のうち青果作業室の前に、売場の25kWとは別の1台（郡山・宮田・秋葉 12.5〜14kW、上熊本・花巻・今宿 14kW）
AC_SEIKA_SHOP_KW = 14.0
# 温暖地の大きい店の値（答え: 富田林・天理嘉幡・名古屋秋葉・上熊本）。寒冷地は上の値のまま
#   惣菜: 14kW（関片倉・下関長府・桂川土居・須恵旅石。寒冷地と同じ値）。12.5kW の店もある（秋葉・富田林・天理嘉幡）ので機器表で確かめる
#   事務: 秋葉 24.7m2・上熊本 27.4m2・関片倉 35.4m2 は 7.1kW。須恵旅石 35m2 は 10kW。富田林 35.7m2・天理嘉幡 34.8m2 の 14kW は、事務室だけ氷蓄熱マルチを使う店の値
#         → 7.1kW を標準にし、氷蓄熱の店は 14kW と注記する（面積 30m2 で分けていたのを関片倉の答えで改めた）
#   精肉: 富田林・天理嘉幡 51.5m2 は 12.5kW、上熊本 66.4m2 は 14kW → 0.225kW/m2（秋葉の 10kW だけ合わない）
#   青果: 須恵旅石 44m2 は 10kW、御所 51.8m2・桂川土居 56m2 は 12.5kW、下関長府 96m2 は 20kW → 0.22kW/m2（桜井粟殿 57m2 の 14kW だけ合わない）
#   生ごみ庫: 須恵旅石 11m2・御所 12.2m2 は 2.8kW、下関長府 16m2 は 4.0kW、桂川土居・桜井粟殿 18m2 は 5.6kW → 面積で分ける（4.0kW は1店だけの根拠）
#   鮮魚: 下関長府 48m2 は 10kW、御所・須恵旅石 51m2・桂川土居 54m2・山鹿 54.5m2 は 12.5kW → 0.23kW/m2（桜井粟殿 51m2 の 14kW だけ合わない）
#         意匠図が2019年10月までの7店（箕面森町・橿原豊田・嬉野・日南平野・大町・山鹿・千代田。50〜52m2 前後）は、全部 10kW → 時期で分ける
AC_SEINIKU_EARLY = 10.0
AC_KW_M2_WARM = (("精肉", 0.225), ("青果", 0.22), ("鮮魚", 0.23))
AC_GARBAGE_WARM = ((14.0, 2.8), (17.0, 4.0))      # (この面積未満 [m2], 能力 [kW])。これより広ければ AC_KW_FIX の 5.6kW
# 寿司作業室のルームエアコン: 16.2m2 の嬉野・月寒は 3.6kW、17.0m2 の10店は 4.0kW（橿原豊田だけ 5.6kW）→ 面積で分ける
AC_SUSHI = (16.6, 3.6)           # (この面積未満 [m2], 能力 [kW])。これより広ければ AC_KW_FIX の 4.0kW
AC_SUSHI_WIDE = (20.0, 5.6)      # (この面積以上 [m2], 能力 [kW]): 新唐津 20.5m2 は 5.6kW。17m2 の 4.0kW と同じ m2 あたりなら 4.8kW で、機種の並びの1つ上（温暖地の1店だけの根拠。寒冷地の苫小牧錦岡は 23.6m2 でも 4.0kW）
AC_OFFICE_WARM = 7.1
AC_OFFICE_WARM_TINY = (20.0, 4.0)         # (この面積未満 [m2], 能力 [kW]): 敷戸 16.4m2 は 4.0kW（1店だけの根拠）。7.1kW の店の事務室は 24.7m2 以上
# 意匠図が2019年4月までの店の事務室: 玉津 34.8m2・千代田 34.3m2・伊勢 36.5m2 は 5.6kW（0.16kW/m2）。2019年5月からの大町・山鹿・嬉野・日南平野は 7.1kW。
#   40m2 以上は面積で決める（新唐津 48.9m2 は 10kW）
AC_OFFICE_EARLY = ("2019-05", 40.0, 5.6)      # (意匠図の日付がこれより前, この面積未満 [m2], 能力 [kW])
AC_OFFICE_ICE = 14.0             # 氷蓄熱マルチの店の事務室（富田林・天理嘉幡・御所・橿原豊田。桜井粟殿は氷蓄熱で 12.5kW）
# 近畿の大きい店（大阪・奈良の5店）は、事務室が全部氷蓄熱マルチで、惣菜作業室も他の地域（14kW）と違う。
#   富田林・天理嘉幡・御所・橿原豊田の4店が 事務14・惣菜12.5、桜井粟殿だけ 事務12.5・惣菜14。ほかの地域で氷蓄熱なのは下関長府（7.1kW）だけ
#   惣菜の12.5kWは名古屋秋葉・都農にもあり、近畿だけの値ではない。ほかの地域は14kWの店が多い（4店）ので14kWのまま
KINKI = ("滋賀", "京都", "大阪", "兵庫", "奈良", "和歌山")
AC_KINKI = (("惣菜", 12.5), ("事務", AC_OFFICE_ICE))
# 近畿のうち兵庫の2店（三田・養父）は、どちらも 事務12.5（氷蓄熱）・惣菜14（冷房専用のスポット）
HYOGO = "兵庫"
AC_HYOGO = (("惣菜", 14.0), ("事務", 12.5))
# 東海の2店（名古屋秋葉・伊勢）も惣菜は 12.5kW（伊勢はビルトインダクト型）。事務室は氷蓄熱ではないので、惣菜だけ近畿と同じにする
#   岐阜は時期で分かれる: 岐南八剣（2018-09）は 12.5kW（ビルトインダクト型）、関片倉（2019-11〜12）は 14kW のスポット → 意匠図が2019年10月までの店だけ東海に入れる
TOKAI = ("愛知", "三重")
TOKAI_EARLY = ("岐阜",)
AC_SOZAI_TOKAI = 12.5
# 中国地方の2店（下関長府 28m2 7.1kW・雲南加茂 35.6m2 12.5kW）も事務室が氷蓄熱マルチ。九州・関東・北の店にはない → 30m2 以上の事務室は 12.5kW（能力は雲南加茂1店の根拠）
CHUGOKU = ("鳥取", "島根", "岡山", "広島", "山口")
AC_OFFICE_CHUGOKU = (30.0, 12.5)          # (この面積以上 [m2], 能力 [kW])
# 作業室天井内・売場の除湿機（今宿 機械-08 2.2L/h×6台。大きい店の機器表にはない）
DEHUMID_SMALL = "除湿機 2.2L/h×6台（天井内）"
AC_SIZES = (2.8, 3.6, 4.0, 5.0, 5.6, 7.1, 10.0, 12.5, 14.0, 20.0, 25.0)     # 国内の店舗用エアコンの冷房能力（P280 は 25.0、P160 は 14.0）


NO_AC_ROOMS = ("テナント事務",)     # 空調機を置かない室: 天理嘉幡・関片倉・日向日知屋・桜井粟殿・滝沢・都農・橿原豊田の7店の機器表に、テナント事務室の空調機はない（換気だけ）


def no_ac(name: str) -> bool:
    return any(k in (name or "") for k in NO_AC_ROOMS)


def is_kinki(cond) -> bool:
    """建物条件 prefecture が近畿の、TRIAL の大きい店か。"""
    return is_warm_large(cond) and str(getattr(cond, "prefecture", "") or "").startswith(KINKI)


def is_hyogo(cond) -> bool:
    """建物条件 prefecture が兵庫県の、TRIAL の温暖地の大きい店か。"""
    return is_warm_large(cond) and str(getattr(cond, "prefecture", "") or "").startswith(HYOGO)


def is_chugoku(cond) -> bool:
    """建物条件 prefecture が中国地方の、TRIAL の温暖地の大きい店か。"""
    return is_warm_large(cond) and str(getattr(cond, "prefecture", "") or "").startswith(CHUGOKU)


def is_tokai(cond) -> bool:
    """建物条件 prefecture が愛知県・三重県（意匠図が2019年10月までなら岐阜県も）の、TRIAL の温暖地の大きい店か。"""
    pref = str(getattr(cond, "prefecture", "") or "")
    return is_warm_large(cond) and (pref.startswith(TOKAI) or pref.startswith(TOKAI_EARLY) and is_warm_early(getattr(cond, "design_date", "")))


# 消火水槽の水量を、計算の 1.2 倍にする店: 岐南八剣（機械-07「岐阜市消防指導による」）・伊勢（機械-07 12×1.6×1.2＝23.04m3）。どちらも東海で、ほかの地方の機器表は 19.2m3 のまま
WATER_12_PREF = ("岐阜", "愛知", "三重")
WATER_12_NOTE = ("東海の2店（岐南八剣・伊勢）の設備図は、水源を計算の1.2倍（19.2m³×1.2＝23.04m³）にしています。岐南八剣の図には消防の指導によると書かれています。"
                 "法令の量は上の値で足りますが、水槽の大きさを決める前に、1.2倍が要るかを所轄消防に確かめてください。")


def water_12(cond) -> bool:
    """水源を1.2倍にするよう求められることがある地方の、TRIAL の店か（図の水量は変えず、知らせるだけ）。"""
    return is_trial(cond) and str(getattr(cond, "prefecture", "") or "").startswith(WATER_12_PREF)


# 流水検知装置: 防火区画が3つある店のうち、九州の5店（日南平野・山鹿・大町・須恵旅石・千代田）は区画ごとに1個で3個。
#   ほかの地方は、隣り合う区画を3,000m2前後までまとめて2個（富田林・橿原豊田・十和田東・花巻・苫小牧錦岡。おいらせだけ3個）。
#   九州でも区画が2つの店は2個（桂川土居・日向日知屋・都農）。嬉野は2区画で3個（この決まりでは当たらない）。3,000m2 は消防本部の審査基準の目安で、地方で違うとみられる（推定）
KYUSHU = ("福岡", "佐賀", "長崎", "熊本", "大分", "宮崎", "鹿児島")
SP_OWN_ZONE = 1000.0             # この面積以上の防火区画は、ほかとまとめない [m2]（九州の答えで最も小さい区画は須恵旅石の 1,252m2）


def is_kyushu(cond) -> bool:
    """建物条件 prefecture が九州の、TRIAL の温暖地の大きい店か。"""
    return is_warm_large(cond) and str(getattr(cond, "prefecture", "") or "").startswith(KYUSHU)


def sp_own_zone(cond) -> float:
    """区画ごとに流水検知装置を置く店の、まとめない区画の面積 [m2]。対象外の店は 0。"""
    return SP_OWN_ZONE if is_kyushu(cond) else 0.0


def standard_ac(units, area_of, small: int = 0, warm: bool = False, cold: bool = False, kinki: bool = False, date="", chugoku: bool = False, tokai: bool = False, hyogo: bool = False, kyushu: bool = False):
    """意匠図の型番から読んだ能力（ac_units の design_model）を、過去の機器表の値に直す。戻り値 (直した一覧, [(室名, 型番のkW, 直したkW)])。
    苫小牧錦岡 A-10 は精肉・鮮魚・青果・事務・休憩とも 14kW の型番だったが、設備図の機器表は 7.1〜12.5kW で、過去の店の「能力÷面積」と合った。
    売場は型番のとおり（25kW・14kW）で、直さない。"""
    out, diff = [], []
    for a in units:
        kw = ac_kw(a["room"], area_of.get(a["room"], 0), small, warm, cold, kinki, date, chugoku, tokai, hyogo, kyushu) if a.get("design_model") and area_of.get(a["room"]) else None
        if kw and kw != a["kw"]:
            diff.append((a["room"], a["kw"], kw))
            a = dict(a, kw=kw, label=f"{kw:g}kW 級（意匠図の型番 {a['label']}）")
        out.append(a)
    return out, diff


# 温暖地の大きい店の売場の 25kW 同時ツインの組数 = 売場の面積 × 0.105kW/m2 ÷ 25kW（四捨五入）。青果前の14kWは別に1台。
#   下関長府 2,912m2 12組、関片倉 3,808m2 16組、桂川土居 4,085m2 17組、富田林 4,209m2・天理嘉幡 4,261m2 18組が、5店とも合う。あとの御所 3,805m2 16組も合う。
#   意匠図の型番の数は、下関長府だけ16組で、設備図の12組と違った（ほかの4店は同じ）。三田 4,262m2 は印が16組、設備図は式と同じ18組。雲南加茂 4,203m2 は印が16組、設備図は17組（式は 17.65 で18組。ほぼ同じ広さの富田林・日南平野・都農・橿原豊田は18組なので、式は変えない）。須恵旅石（デシカント空調の併用）と上熊本（28組）には合わない
SHOP_AC_KW_M2 = 0.105
SHOP_AC_KW = 25.0
# 意匠図が2019年7月までの店は、四捨五入でなく切り上げると合う: 養父 3,904m2・新唐津 3,906m2・千代田 3,833m2 が17組、敷戸 2,448m2 が11組、岐南八剣 3,678m2 が16組（四捨五入だと16・16・16・10・15組）。
#   玉津・伊勢・三田・大町・山鹿・雲南加茂は、どちらでも18組（雲南加茂の答えは17組）。8月からの嬉野 4,150m2 17組は切り上げでは合わない
SHOP_AC_CEIL_UNTIL = STORE_INLET_FEW_UNTIL


def shop_ac_count(units, shops, cut: bool, warm: bool, desiccant: bool = False, date=""):
    """意匠図の型番から読んだ売場の25kWの組数を、面積から出した組数と比べる。戻り値 (直した一覧, 説明の文)。
    落としどころ版（cut）で図の方が多ければ、売場に面していない壁の分から外す（下関長府は作業室側の壁の3組がなくなり、残りは最も多い並びから1組減った）。
    図の方が少なければ足し、屋外機は作業室側の外壁に置く（三田: 印は16組、設備図は18組で、2組が作業室側の壁）。
    デシカント空調のある店（須恵旅石）と、室内機の位置まで描かれた店は足さず、知らせるだけにする。"""
    from shapely.geometry import Point
    names = {r.name for r in shops}
    big = [a for a in units if a["room"] in names and a.get("design_model") and a["kw"] >= 20]
    want = sum(r.area_m2 for r in shops) * SHOP_AC_KW_M2 / SHOP_AC_KW
    want = math.ceil(want - 0.01) if "" < str(date or "") < SHOP_AC_CEIL_UNTIL else round(want)
    if not warm or not big or len(big) == want or (len(big) > want and all(a.get("at") for a in big)):      # 室内機の位置まで全部描かれた店は減らさない（千代田: 式は16組、図も答えも17組）
        return units, ""
    s = (f"売場の25kWの空調は、意匠図の型番では {len(big)} 組ですが、過去の温暖地の大きい店（下関長府・関片倉・桂川土居・富田林・天理嘉幡）の設備図と同じ"
         f" {SHOP_AC_KW_M2} kW/m2 では {want} 組です。")
    if cut and len(big) < want and not desiccant and not any(a.get("at") for a in big):
        add = []
        for _ in range(want - len(big)):          # 面積のわりに組数の少ない売場から足す
            r = max(shops, key=lambda r: r.area_m2 * SHOP_AC_KW_M2 / SHOP_AC_KW - sum(a["room"] == r.name for a in big + add))
            add.append(dict(next((a for a in big if a["room"] == r.name), big[0]), room=r.name, x=None, y=None, beside_work=True))
        return units + add, s + (f"足りない {len(add)} 組を足し、屋外機は作業室側の外壁に置きました（三田の設備図にならう。位置は1店だけの根拠）。"
                                 "意匠図の設計者に屋外機の置き場所を伝え、負荷計算は空調の設計者に確かめてください。")
    if not cut or len(big) < want:
        if len(big) < want and all(a.get("at") for a in big):      # 玉津: 意匠図の下地材図の四角は売場34・風除室1で、設備図は風除室の1台と売場の1台を組にした18組（36台）と、青果の前の1台。伊勢・敷戸も風除室に1台
            s += "室内機の印は、風除室にある物も数えてください。過去の店（玉津・伊勢・敷戸）は、風除室の1台が売場の1台と組になっています。青果の前の14kWは室内機1台です。"
        return units, s + ("図の数のまま描きました。" if len(big) > want else "図の数のまま描きました。デシカント空調など、外気を処理する空調の併用がないか確かめてください。")
    side = {}
    for a in big:                       # 屋外機の並び: 同じ壁（x か y がほぼ同じ）で 4m 以内に続くもの
        g = next((g for g in side.values() if any(math.dist((a["x"], a["y"]), (b["x"], b["y"])) < 4000 for b in g)), None)
        g.append(a) if g else side.setdefault(len(side), [a])
    rows = sorted(side.values(), key=lambda g: min(r.poly.distance(Point(a["x"], a["y"])) for a in g for r in shops))
    drop = []
    while len(drop) < len(big) - want:
        far = [g for g in rows if g and min(r.poly.distance(Point(g[0]["x"], g[0]["y"])) for r in shops) > 3000]
        drop.append((far[-1] if far else max(rows, key=len)).pop())
    return [a for a in units if not any(a is d for d in drop)], s + f"設備図に合わせて {want} 組にし、売場に面していない壁の屋外機から外しました。負荷計算は空調の設計者に確かめてください。"


# 温暖地の大きい店で、排気を正面ではなく作業室側の外壁へ出す室。換気の図を見直した12店のうち、
#   三田・都農・桂川土居・嬉野・箕面森町・日南・関片倉（喫煙室だけ確認）・日向日知屋・橿原豊田の9店が作業室側、御所・富田林・天理嘉幡の3店が正面（桜井粟殿は未確認）
#   休憩室は9店が正面で3店（三田・都農・桂川土居）が作業室側、客用便所・便房は全店が正面なので、正面のままにする
SIDE_VENT_ROOMS = ("事務室", "喫煙室")


def side_vent(name: str) -> bool:
    return any(k in (name or "") for k in SIDE_VENT_ROOMS) and "テナント" not in (name or "")


def ac_kw(name: str, area_m2: float, small: int = 0, warm: bool = False, cold: bool = False, kinki: bool = False, date="", chugoku: bool = False, tokai: bool = False, hyogo: bool = False, kyushu: bool = False):
    """TRIAL の室の空調能力の目安 [kW]。能力の並びのうち、面積から出した値に最も近いもの。表にない室は None。"""
    n = name or ""
    if hyogo and "テナント" not in n and any(k in n for k, _ in AC_HYOGO):
        return next(kw for k, kw in AC_HYOGO if k in n)
    if warm and not small and is_old_outside_kyushu(date, kyushu):
        kw = next((kw for k, a, b, kw in AC_OLD if k in n and a <= area_m2 < b and area_m2 > 0), None)
        if kw:
            return kw
    if kinki and "テナント" not in n and any(k in n for k, _ in AC_KINKI):
        return next(kw for k, kw in AC_KINKI if k in n)
    if tokai and "惣菜" in n:
        return AC_SOZAI_TOKAI
    if warm and not small and re.search("生ごみ|生ゴミ", n) and area_m2:
        kw = next((kw for a, kw in AC_GARBAGE_WARM if area_m2 < a), None)
        if kw:
            return kw
    if small != 1 and "寿司" in n and 0 < area_m2 < AC_SUSHI[0]:
        return AC_SUSHI[1]
    if warm and not small and "寿司" in n and area_m2 >= AC_SUSHI_WIDE[0]:
        return AC_SUSHI_WIDE[1]
    for k, kw in (AC_KW_FIX_SMALL2 if small == 2 else AC_KW_FIX_SMALL if small else ()) + AC_KW_FIX:
        if k in n:
            return kw
    if cold and not small and "青果作業" in n:
        return AC_SEIKA_COLD
    warm = warm and not small
    if warm and "事務" in n and "テナント" not in n and 0 < area_m2 < AC_OFFICE_WARM_TINY[0]:
        return AC_OFFICE_WARM_TINY[1]
    if warm and chugoku and "事務" in n and "テナント" not in n and area_m2 >= AC_OFFICE_CHUGOKU[0]:
        return AC_OFFICE_CHUGOKU[1]
    if warm and "事務" in n and "テナント" not in n and "" < str(date or "") < AC_OFFICE_EARLY[0] and 0 < area_m2 < AC_OFFICE_EARLY[1]:
        return AC_OFFICE_EARLY[2]
    if warm and "精肉" in n and is_warm_early(date):
        return AC_SEINIKU_EARLY
    lo = AC_OFFICE_SMALL2 if small == 2 and "事務" in n and "テナント" not in n else AC_OFFICE_WARM if warm and "事務" in n and "テナント" not in n else next((v for k, v in AC_MIN if k in n), 0)
    if warm and "青果作業" in n:
        lo = AC_SEIKA_WARM_MIN
    for k, w in (AC_KW_M2_SMALL2 if small == 2 else AC_KW_M2_SMALL if small else AC_KW_M2_WARM if warm else ()) + AC_KW_M2:
        if k in n:
            return max(lo, min(AC_SIZES, key=lambda s: abs(s - w * area_m2)))
    return None


# ---- グリース阻集器の置き方: 図面に記載がなければ作業室ごとの室内型（2026-12-23 ユーザー決定。12/16 の「温暖地は屋外1台」を TRIAL だけ改めた）
#   寒冷地扱いでない店の設計図: 室内9店（岩出・足利・鳥取・赤穂・草津矢橋・宮若宮田・名古屋秋葉・上熊本・今宿）、屋外3店（大田・吉岡・利府）
GT_MODE = "indoor"
GT_COLD_OFFSET = 450         # 冷蔵庫・冷凍庫の壁から阻集器の芯まで [mm]（富田林・天理嘉幡・関片倉・東水巻ほかの答え 約400〜600）
# ---- グリース阻集器の型 [L]: 伊勢崎・草津矢橋・宮若宮田・名古屋秋葉・上熊本・苫小牧錦岡・天理嘉幡の7店は 65・80・100 型、
#      おいらせ・花巻・今宿の3店は 65・84・104（HGR-N50P・N70P・N100P）。多い方を標準にする。ベーカリーは上熊本 GT-2
#      65・80・100 は型番の数字で、苫小牧錦岡・天理嘉幡の機器表の実容量は 50・75・100L
GT_LITER = (("精肉", 65), ("鮮魚", 80), ("寿司", 80), ("惣菜", 100), ("ベーカリー", 80))
GT_NOTE = ("TRIAL の阻集器の 65・80・100 は型番の数字です。苫小牧錦岡・天理嘉幡の機器表の実容量は 50・75・100L なので、"
           "容量の計算には機種の実容量を使ってください。")


GT_REAL_LITER = {65: 50, 80: 75, 100: 100}      # 型番の数字 → 機器表の実容量 [L]（苫小牧錦岡・天理嘉幡・千代田・大町・山鹿・嬉野・日南平野・三田・御所・新唐津・十和田東・月寒・玉津の13店）


def gt_label(names: str, table: float = 0.0, drawn: dict | None = None) -> str:
    """図に書く阻集器の大きさ。過去の店の型番で決めたときは、型番と実容量を並べる。図面に室ごとの容量があれば、その値だけを書く。"""
    lit = gt_liter(names, table, drawn)
    if lit is None:
        return ""
    real = None if any(k in (names or "") for k in (drawn or {})) else GT_REAL_LITER.get(lit)
    return f"{lit}型・実容量{real}L" if real else f"{lit}L"


def gt_liter(names: str, table: float = 0.0, drawn: dict | None = None):
    """阻集器の容量 [L]。平面詳細図・機器表の記載 drawn {室名に含む語: L} があればそれを使う（図面優先のユーザー決定）。
    工事区分表などに1つだけ書かれた容量 table は下限とみなし、TRIAL の機器表の実績と比べて大きい方にする
    （今宿: 区分表 A-02 は 50L、設備図の機器表は 65・84・104L だった）。"""
    d = [v for k, v in (drawn or {}).items() if k in (names or "")]
    if d:
        return max(d)
    return max([v for k, v in GT_LITER if k in (names or "")] + ([table] if table else []), default=None)


# ---- 床下の排水: 2つ以上の器具が合流する室内の横主管は 100A（宮若宮田・名古屋秋葉・上熊本の詳細図。枝は 40〜75A）
DRAIN_MAIN_MIN = 100

# ---- 消火器: 作業室（厨房）まわりは強化液 3L にする。本数は増やさない（宮田 30本・名古屋秋葉 31本は床全体で数えた本数だけ。
#      郡山八山田は別に17本を足して 52本）。名古屋秋葉は消防の指示で全部が強化液3型（延べ/100/2 = 27本以上）
EXT_KITCHEN = "消火器 強化液3L（厨房）"

# ---- 通気: 便所だけ 65A で外壁の通気金物へ。作業室の床排水・流しには付けない（草津矢橋・郡山八山田・名古屋秋葉 通気金物65A 2か所）
VENT_A = 65

# ---- 屋外の汚水主管: 取付管・公共桝が 150A より細い店は、負荷で足りる口径まで主管を下げる（名古屋秋葉 機械-03: 主管125A、公共桝から先 100A）
SEWER_MAIN_MIN = 125

# ---- 屋外の汚水桝: 過去の店は管径×120（150Aで18m）より細かく置く。まっすぐな所の間隔は 8〜12m が多い（答えの設備図19店で、隣どうしの間隔の9割が収まる長さは、真ん中の店で約11.7m）。
#      13m で割り付けると28店の合計で桝が124か所足りず、10m なら差がいちばん小さい
PIT_GAP_M = 10.0

# ---- 雨水: 竪樋ごとに最寄りの側溝・集水桝へ短く接続（郡山八山田 機械-03「側溝へ接続」21か所）
RAIN_STUB_M = 1.5
# 屋根の雨水: 雨水桝を外周の主管（150〜350A、1/200以上）でつないで、側溝・調整池・地下貯留へ流す店が多い
#   （大町・山鹿・日南平野・三田・嬉野・箕面森町・橿原豊田・桂川土居・桜井粟殿・下関長府・須恵旅石・御所・日向日知屋・天理嘉幡・十和田東・上熊本・宮田の配置図に、200A以上の雨水管がある）。
#   竪樋ごとに側溝へ直結するのは、側溝が建物のすぐそばにある店（郡山八山田・富田林・間々田・滝沢の西側）
RAIN_MAIN_NOTE = ("過去の店の配置図は、雨水桝を外周の主管でつなぐ形が多数です（大町・山鹿・日南平野・桂川土居ほか）。側溝が建物のすぐそばにあって竪樋ごとにつなげる店は、"
                  '建物条件 rain_route を "ditch" にすると直結で描きます（郡山八山田・富田林・間々田）。')


def rain_direct(cond) -> bool:
    """雨水を外周の主管でまとめず、竪樋ごとに近くの側溝へつなぐ店か（建物条件 rain_route）。"""
    return getattr(cond, "rain_route", "") == "ditch"


# ---- カゴ付SUS排水桝 DT-1: 鮮魚・寿司・生ごみ庫（伊勢崎、郡山八山田 DT-1×3、宮田 3か所）
DT_ROOMS = ("鮮魚作業室", "寿司作業室", "生ごみ", "生ゴミ")
#      ほかの作業室・作業室の冷蔵庫の床排水もカゴ付の桝 DT-2（おいらせ 7か所: 青果冷蔵庫・青果・鮮魚冷蔵庫・惣菜2・精肉2、花巻 10か所）
DT2_USES = ("workroom", "cold")

# 公共桝の仮の位置: 天理嘉幡は、既存の汚水人孔がある国道側ではなく、店のすぐ横に新しくできる開発道路が正解だった
SEWER_HINT = ("建物のすぐ横に新しい開発道路ができる店では、既存の人孔がある道路ではなく、その開発道路の新しい本管へつなぐことがあります"
              "（天理嘉幡）。開発の計画図で、新しい本管の有無と位置を確かめてください。"
              "既設の公共桝が敷地内に残っている店では、そこへつなぎ、2か所に分けることもあります（下関長府は、近い側の法定外道路ではなく、離れた2か所の既設の公共桝だった。赤穂も2か所）。"
              "配置図・下水道の台帳で、既設の公共桝の数と位置を先に確かめてください。")

# 量水器の仮の位置: 答えの設備図は、大きい道路（国道など）に面した敷地の角が多い。公共桝と同じ側とは限らない
#   （富田林は公共桝が北側、量水器は約160m離れた南西の角だった。北側に仮定して外れ。上熊本も外れ）
METER_HINT = ("過去の店の答えは、大きい道路（国道など）に面した敷地の角が多く、公共桝と同じ側とは限りません"
              "（富田林は公共桝が北側、量水器は国道側の南西の角。関片倉は公共桝が南の市道、量水器は 150A の水道本管がある西の市道）。敷地が2本以上の道路に面するときは、上水管の太い道路側も候補です。水道本管のある道路を配置図・水道の台帳で確かめてください。")


# 屋外の排水が長く、公共桝が浅い店は中継ポンプ槽で送る: 関片倉（外周約130m、3.0m3・50φ 239L/分×8m・0.75kW×2台交互）、
#   須恵旅石（公共桝 GL-0.8〜-1.0m、3.0m3・50φ 234L/分×8m×2台、約95m圧送）
SEWER_RELAY = "関片倉・須恵旅石は公共桝が浅く、外周の最後に中継ポンプ槽 3.0m³（50φ・約240L/分×8m×2台交互）を置いた"
RELAY_PIPE = 100             # 中継ポンプ槽から公共桝までの圧送管 [A]（須恵旅石 VP100、御所 100A）
# 1/100 では公共桝に届かない店の、屋外の汚水管の勾配（落としどころ版だけ、要確認）。桜井粟殿・下関長府・今宿の設備図の注記「1/150以上」
SEWER_GENTLE = 1 / 150
# 冷ケースの床下の横主管が 1/100 では基礎梁の孔に収まらない店の勾配（落としどころ版だけ、要確認）。緩くても入らなければ梁の下を通す（須恵旅石 86m）。
#   桜井粟殿（69・47m）・桂川土居（46・49m）・日向日知屋は、長い系統も起点 GL-0.45m 前後のまま外へ出している
CASE_GENTLE = (1 / 150, 1 / 200)


# ---- 寒冷地（cold_region）: 給水の埋設は、水道事業者の最低の深さ（0.6m）ではなく凍結深度で決める
#      郡山八山田 機械-03 1.0〜1.2m、おいらせ 機械-03・04 1.2m（特記 機械-01 は1.5m）
#      花巻 機械-03 1.2m（同じ設計図の中で、特記 機械-01 は1.5m、機械-04・05 の注記は0.6m と食い違う → 深い方を採る）
COLD_WATER_DEPTH = 1.2
#      便所・ポンプ室に電気ヒーター。能力は約0.205kW/m2（おいらせ 機械-10 EH-1〜6: 3.5・3.5・1.75・2.5・1.25・2.0kW の6室とも 0.195〜0.21）
COLD_HEATER_KW_M2 = 0.205
COLD_HEATER_FIX = (("ポンプ室", 2.0),)       # おいらせ 9.7m2・花巻 9.0m2 とも 2.0kW
# 延べ約3,000m2 の小型店の空調機器表: 札幌屯田 女3.0・男3.5・便房1.25・ポンプ室1.75、月寒 3.0・3.0・1.25・1.75（月寒の衛生の機器表は 1.0〜2.0 で違う）
COLD_HEATER_SMALL2 = (("ポンプ室", 1.75), ("便房", 1.25), ("福祉", 1.25), ("客用トイレ", 3.0))
COLD_HEATER_ROOMS = ("トイレ", "便所", "便房", "ポンプ室")

# ---- 浄化槽の処理対象人員: 物販の 0.075人/m2 に作業室（厨房）の分が加わる。宮田 450人、おいらせ 490人（5,267m2、機械-15・設置届出書）
SEPTIC_N_HIGH = 0.1041   # 桂川土居 機械-15 565人（5,431m2）。おいらせ・宮田は 0.093。苫小牧錦岡は 435人（5,745m2 = 0.076人/m2。物販の 0.075 どおり）だったので、この値は上限として注記だけに使う
SEPTIC_PUMP_OUT = "65〜75A（おいらせ65A、大町は435人槽で75A）"
SEPTIC_PUMP_A = 50        # 放流ポンプの吐出管（おいらせ 機械-15・18: 50A 0.12m3/分 0.4kW×2）

# ---- 過去の店の数量 [m2 に1つ]（延べ面積 ÷ 数）。作図のたびに比べ、範囲を外れたら「要確認」にする（selfcheck）。最後の列は苫小牧錦岡 5,745m2
#      名古屋秋葉 5,423m2・上熊本 7,549m2・おいらせ 5,267m2・花巻 5,055m2・郡山 8,926m2・今宿 1,986m2 の答えの数
#      続けて 富田林 5,706m2・天理嘉幡 5,598m2（消火器は屋外の分も入れた数）、関片倉 5,146m2（消火器は屋外の記載がないので入れない）、日向日知屋 5,613m2・下関長府 4,013m2・桂川土居 5,431m2・須恵旅石 6,340m2、桜井粟殿 4,630m2・御所 5,006m2・滝沢 5,300m2・都農 5,778m2
#      須恵旅石の汚水桝15か所は、ほかの店よりずっと少なく、範囲が広がりすぎて点検にならないので入れない
PAST_COUNTS = (
    ("消火器", (31, 39, 32, 31, 15, 31, 32, 30, 28, 23, 32, 35, 30, 32, 33, 32, 28), (5423, 7549, 5267, 5055, 1986, 5745, 5706, 5598, 5613, 4013, 5431, 6340, 4630, 5006, 5300, 5778, 3000)),
    ("補助散水栓", (4, 6, 5, 4, 8, 4, 6, 5, 6, 7, 6, 5, 6, 4, 6, 6, 6, 3), (5423, 7549, 5267, 5055, 8926, 5745, 5706, 5598, 5146, 5613, 4013, 5431, 6340, 4630, 5006, 5300, 5778, 3000)),
    ("汚水桝", (23, 33, 33, 27, 22, 29, 40, 30, 25, 33, 42, 24, 31, 23, 35, 20, 33), (5423, 7549, 5267, 5055, 1986, 5745, 5706, 5598, 5146, 5613, 4013, 5431, 4630, 5006, 5300, 5778, 3000)),
)
