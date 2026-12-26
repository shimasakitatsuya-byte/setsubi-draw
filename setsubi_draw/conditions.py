"""建物条件（入力画面・JSONファイルで指定する項目）。"""
from __future__ import annotations
import json
from dataclasses import dataclass, field, asdict

# 消防法施行令 別表第一 の主な項（入力画面の選択肢）
FIRE_USES = {
    "1イ": "劇場・映画館・演芸場・観覧場",
    "1ロ": "公会堂・集会場",
    "2イ": "キャバレー・ナイトクラブ等",
    "3ロ": "飲食店",
    "4": "百貨店・マーケット・物品販売店舗・展示場",
    "5イ": "旅館・ホテル・宿泊所",
    "5ロ": "寄宿舎・下宿・共同住宅",
    "6イ": "病院・診療所・助産所",
    "6ロ": "老人短期入所施設・特別養護老人ホーム等",
    "6ハ": "老人デイサービス・保育所等",
    "7": "学校",
    "8": "図書館・博物館・美術館",
    "9イ": "公衆浴場（蒸気浴場・熱気浴場等）",
    "10": "車両の停車場・船舶航空機の発着場",
    "11": "神社・寺院・教会",
    "12イ": "工場・作業場",
    "13イ": "自動車車庫・駐車場",
    "14": "倉庫",
    "15": "事務所等（前各項に該当しない事業場）",
    "16イ": "複合用途（特定用途を含む）",
    "16ロ": "複合用途（特定用途を含まない）",
}
# 建築基準法 別表第一 の特殊建築物に当たる項（排煙 令126条の2 の判定用。換気の N≦3 には使わない）
SPECIAL_BUILDING_USES = {"1イ", "1ロ", "2イ", "3ロ", "4", "5イ", "5ロ", "6イ", "6ロ", "6ハ", "7", "8",
                         "9イ", "13イ", "14", "16イ"}
# 建築基準法28条3項の「特殊建築物の居室」＝別表第一(い)欄(一)項（劇場・映画館・演芸場・観覧場・公会堂・集会場）だけ。
# 令20条の2 の N の上限が 3m2/人 になるのはここだけで、物販店舗・飲食店などは「その他の居室」（上限 10m2/人）
VENT_N3_USES = {"1イ", "1ロ"}
# 消防法上の特定防火対象物
SPECIFIC_USES = {"1イ", "1ロ", "2イ", "3ロ", "4", "5イ", "6イ", "6ロ", "6ハ", "9イ", "16イ"}


@dataclass
class FloorInfo:
    name: str = "1F"           # 階名
    level: int = 1             # 階（地下は負: B1=-1）
    path: str = ""             # 平面図ファイル
    floor_height: float = 4.0  # 階高 [m]
    windowless: bool = False   # 無窓階（消防法施行規則5条の3）
    offset: tuple | None = None  # 図面の平行移動 [mm]（未指定なら通り芯符号で自動）
    # 室名の補足 [(x, y, 室名)]（図面座標 mm）: 室名が室の外に書かれている図面用
    label_hints: list = field(default_factory=list)
    # 防火区画線の補足 [[(x, y), ...], ...]（図面座標 mm）: 区画線が専用レイヤにない図面用（防煙区画と同じ層など）
    fire_polylines: list = field(default_factory=list)
    # 壁線の補足 [[(x, y), ...], ...]（図面座標 mm）: 間仕切りが一部しか壁レイヤにない図面用
    #   宮若宮田 A-12: 寿司作業室と鮮魚作業室の間仕切りの上半分が壁芯(1-1)の点線だけ
    wall_polylines: list = field(default_factory=list)
    # ゴンドラ（陳列棚）レイアウトのレイヤ（JWW "G-L"）: 売場のSPを通路に沿って並べる
    gondola_layers: list = field(default_factory=list)
    # 防火区画線のレイヤ（JWW "G-L"）: レイヤ名のない図面で「防火区画」の文字が載る層（草津矢橋 A-10: 1-7）
    #   "-1-F" のように頭に - を付けた層は、名前が「区画ライン」でも読まない（防煙垂壁の線が混ざる図面。上熊本 A-10）
    fire_layers: list = field(default_factory=list)
    # 壁として読むレイヤ（JWW "G-L"。":solid" で点線種も壁、":ortho" で水平・垂直線だけ）。CLI の --wall-layers より後
    #   郡山八山田 A-101: 外壁の一部が寸法線(1-1)・AW(7-4)・構造(1-2)に、プレハブ冷蔵庫が点線種(2-1)で描かれている
    wall_layers: list = field(default_factory=list)
    # 室の形を直接指定 [{"name": "精肉作業室", "poly": [[x, y], ...]}]（図面座標 mm）: 壁線が粗く室の自動認識が合わない図面用。
    #   指定があれば自動認識した室と建物外形をこれに置き換える（名古屋秋葉 A-10）
    room_polys: list = field(default_factory=list)
    # 図面から読んだ器具の位置 [[x, y, 種類]]（種類は rules.FIXTURES のキー）。器具のある室は推定配置をしない
    #   種類 "none" は「図面に器具がない室」の印（大きさからの推定もしない。上熊本 休憩室2）
    fixture_points: list = field(default_factory=list)
    # 冷ケース（ショーケース）の排水: ピット掘込図（JWW）とその排水点の層・円の半径
    #   例 {"path": "A-22.jww", "layer": "3-1", "radius": 100}（排水点は小円。平面図と共通の文字で位置合わせ）
    #   図が届いていない店は {"points": [[x, y], ...], "note": 根拠}（平面図座標 mm。計算書に仮定と書く）
    #   "exits": [[x, y], ...] は、図面で冷ケースの横主管の行き先（桝・基礎梁の孔）が決まっている店（beam_sleeves がある店だけ。三田 開発図の桝 M1・M17）
    case_drain: dict = field(default_factory=dict)


@dataclass
class BuildingConditions:
    fire_use: str = "15"                 # 消防法施行令別表第一の項
    total_area: float = 0.0              # 延べ面積 [m2]（0なら平面図×階数で推定）
    floors_above: int = 1                # 地上階数
    floors_below: int = 0                # 地下階数
    height_m: float = 0.0                # 建物高さ [m]
    structure: str = "fireproof"         # fireproof(耐火) / quasi(準耐火) / other
    interior_finish: bool = True         # 内装を難燃材料以上で仕上げ（令11条2項の倍読み）
    site_area: float = 0.0               # 敷地面積 [m2]（法規の確認表。消防用水・開発許可）
    zoning: str = ""                     # 用途地域・地区（例 "準工業地域・法22条区域"）
    gas_supply: str = ""                 # none（使わない）/ city（都市ガス）/ lpg
    fire_zone_areas: dict = field(default_factory=dict)    # 防火区画ごとの面積 [m2]（面積表の値）
    window_check: list = field(default_factory=list)       # 無窓階の算定 [床面積 m2, 有効な開口部 m2]
    hs_sprinkler: bool = False           # 高感度型ヘッド（r=2.6m）
    sp_plan_radius: float = 0.0          # 設計図（消火平面図）に描かれた散水の円の半径 [m]。機器表の値と比べる点検に使う
    sp_radius: float = 0.0               # 消火設備の機器表のヘッドの有効散水半径 [m]（宮若宮田: 超高感度1種 2.8）。0=上の区分の値
    ceiling_h: float = 2.7               # 天井高 [m]
    shop_area_per_person: float = 5.0    # 物販の売場の1人あたり面積 [m2/人]（省エネ計算のスーパーの売場 5。法の上限 10、換気計算の目安 3）
    shop_window_vent: bool = False       # 売場に換気上有効な開口（法28条2項、床面積の1/20以上）がある。True なら売場は令20条の2 を求めず 24時間換気だけ
    sushi_hood_m3h: float = 0.0          # 寿司作業室のフード排気 [m3/h]（厨房図・機器表にフードがある店だけ。郡山八山田 FEK-7 2,560）
    slab_t: float = 0.15                 # スラブ厚 [m]
    beam_depth: float = 0.7              # 大梁せい [m]（スラブ上端から）
    evac_verified: bool = False          # 全館避難安全検証法（令129条の2）で安全性を確かめた建築物
    smoke_natural: bool = False          # 自然排煙が可能（開放可能部分≧床面積1/50）
    kitchen_kw: float = 20.0             # 厨房の火気使用量 [kW]
    hood_coef: int = 40                  # 40KQ(フードなし)/30KQ(I型)/20KQ(II型)
    vent: str = "pipe"                   # pipe（通気管）/ aav（通気弁・通気金物）/ auto（機械設備図から判別）
    mech_spec: str = ""                  # 機械設備特記仕様書（JWW）
    hot_water: str = "auto"              # auto / central / local / none
    outdoor_unit_xy: tuple | None = None  # 屋外機位置 [mm]（未指定なら外壁上に自動）
    floors: list = field(default_factory=lambda: [FloorInfo()])
    force: dict = field(default_factory=dict)   # 判定の上書き {"SP": True, ...}
    force_basis: dict = field(default_factory=dict)   # 上書きの根拠（特記仕様書・設計者指定など）
    # 条例・行政指導・施主標準・令32条特例など、法令の一般規定以外の追加ルール
    #   {"key": "SP", "required": true, "basis": "○○市火災予防条例 第○条"}
    local_rules: list = field(default_factory=list)
    # 厨房機器メーカーの給排水設備図（接続点を読み取り、平面図に自動で位置合わせする）
    #   {"path": "惣菜.pdf", "page": 5, "scale": 50, "room": "惣菜作業室"}  page省略時は自動検出
    #   "points": [["CW"|"HW"|"D", 口径, x, y, 注記], ...] があれば、自動の読取りの代わりにこの点（平面図座標 mm）を使う
    #   （引出線を追えない図、厨房図より新しい配置図がある室。今宿 青果・鮮魚）
    #   厨房図が届いていない店は "path" を省き、平面図の給排水の印から拾った points だけでよい（天理嘉幡）
    kitchen_sheets: list = field(default_factory=list)
    vent_table: str = ""               # 換気設備機器表（JWW）: 室ごとの換気扇・給気ファンの風量（計算値より優先）
    # 平面詳細図・機器表など（JWW）: 「ＧＴ」「グリストラップ」の記載があれば GT を図面どおり室内型にする
    detail_plans: list = field(default_factory=list)
    gt_indoor: bool = False            # GTを作業室ごとの室内型にする（平面詳細図に室内の「ＧＴ」の記載がある等。草津矢橋 A-11,12）
    gt_outdoor: bool = False           # GTを屋外1台にまとめる（図面で屋外と分かったとき。大田・吉岡・利府）。TRIAL・寒冷地・改修の室内の標準や gt_indoor より優先
    kitchen_fuel: str = "gas"          # 厨房の熱源 gas / electric（電気厨房は令20条の3の火気使用室に当たらない。グロッサリア館 機械-08「ガスの使用はない」）
    # A/B/C工事区分表を出す（テナント出店）。施主の一括発注（市の改修等）は False＝全て本工事。
    # None（未指定）: TRIAL標準の新築は施主（TRIAL）自らの発注なので、TRIAL の関連工事区分表の「本工事／別途」で書く（宮田 A-02〜04）。それ以外は A/B/C
    koji_abc: bool | None = None
    raised_floor: bool = False         # 上げ床（床下点検口・床下配管ができる。グロッサリア館 FL=GL+800）: 改修でも GT を屋外に置ける（機械-10 GT 屋外2台）
    gt_points: list = field(default_factory=list)   # 図面の GT の位置 [(x, y)]（平面図座標 mm）。作業室の中ならそこに置く
    hoods: list = field(default_factory=list)   # 厨房図のフード寸法 [{"room": "惣菜作業室", "w": 1200, "d": 850}]: 面速0.3m/sで排気量を出す
    # 図面に機種と位置が書かれた換気扇 [{"room": 室名, "x", "y": 外壁の吐出口, "m3h": 風量, "label": 機種, "at": 吸込口 [x, y] または [[x, y], ...], "wall": 壁付（ダクトなし）}]
    #   名古屋秋葉 A-10 の層 E-8/E-9（売場の有圧換気扇・惣菜のフード系統）。ある室は計算値・標準値より優先
    #   図面になく設計側で足した換気扇は "assumed": true（計算書に「仮定」と書く）
    #   意匠図に印がなく、売場の台数・位置を過去の店から仮定したときは "design_model": true と "unmarked": true（風量の決め方は印のある店と同じで、計算書に「仮定」と書く）
    # vent_units の m3h は、図か機器表に風量があるときだけ入れる。型番の印だけなら入れない（None）か 0 にする。どちらも同じ扱いで、TRIAL標準の風量になる
    vent_units: list = field(default_factory=list)
    # 売場の給気ファン [{"room": 室名, "x", "y": 外壁の取入口, "to": [x, y] 吹出口, "m3h": 風量, "label": "FS-1", "via": [[x, y], ...]}]
    #   図面に売場の外気の記載がない店で、1人毎時30m3 の外気を機械で入れる（上熊本 2026-12-22 ユーザー指示）
    supply_fans: list = field(default_factory=list)
    # 点検に使う、面積表の値 {"店舗(1)": 1557.82} と、別の図面との数の比べ [["冷ケース排水の立上り", 46, 45, "A-33"]]
    area_check: dict = field(default_factory=dict)
    count_check: list = field(default_factory=list)
    # 図面に機種と位置が書かれた空調 [{"room": 室名, "x", "y": 屋外機, "kw": 冷房能力, "label": 機種}]
    #   "design_model": true は意匠図の型番から読んだ能力（設備図の機器表ではない）。TRIAL では過去の機器表の値に直す。vent_units の design_model は風量が仮の値という印
    #   "at": [[x, y], ...] は図面に描かれた室内機（天井カセット）の位置。同時ツインは2点（東水巻 A-10）。能力は点の数で等分する
    #   x・y は省ける（屋外機の位置が図面にない店）。隣の店との界壁がある区画の売場は屋上、ほかは正面と界壁を避けた最寄りの外壁の前に置く
    #   "roof": true は屋上の屋外機、"kind" は室内機の形（"壁掛"・"スポット"。TRIAL は室名から決める）
    ac_units: list = field(default_factory=list)
    # 図面に描かれた売場のエアー搬送ファンの位置 [[x, y], ...]。あれば台数・位置とも標準の割り付けより優先する（東水巻 A-10）
    air_movers: list = field(default_factory=list)
    # 消火ポンプが自分の区画にない店（複合の建物の1区画）の、消火管の受け口 [x, y, 名前]。SP・屋内消火栓の管をここから引く（東水巻 A-10「消防設備」）
    fire_source: list = field(default_factory=list)
    # 隣の区画・隣の建物に接する外壁（界壁） [[[x, y], [x, y], ...], ...]。ここには排水・空調ドレンの出口と竪樋を置かない（東水巻: 南と西の壁）
    party_walls: list = field(default_factory=list)
    # 図面・開発図に書かれた機器と配管をそのまま写す: given_points [[x, y, 記号の文字]]、given_pipes [{"sys": "RD", "label": "RD 250A", "pts": [[x, y], ...]}]
    #   given_pipes に RD があれば雨水は自動で引かない（名古屋秋葉 開発図 雨水排水図）
    given_points: list = field(default_factory=list)
    given_pipes: list = field(default_factory=list)
    given_note: str = ""               # その根拠（図面名）
    detail_views: list = field(default_factory=list)   # 拡大図の範囲 [{name, box:[x0,y0,x1,y1], floor?}]。系統ごとにPNGを追加で描く
    store_transfer: bool | None = None  # TRIAL の倉庫（100m2以上）に送風機・換気扇を置く。False=倉庫の専用の換気を設けない。None=自動（寒冷地で売場に排気扇がある店は設けない。おいらせ・花巻）
    elec_points: list = field(default_factory=list)   # 屋外のキュービクル・発電機のそばの消火器の位置 [[x, y, 名前]]（花巻 機械-10）
    # 意匠図に描かれたスプリンクラーのヘッドの位置 [[x, y], ...]（平面図座標 mm）。円の半径は sp_plan_radius に入れ、sp_radius には写さない。
    #   ふつうは参考（数と半径の食い違いを知らせる）だけに使い、ヘッドは柱割りの計算で置く。意匠図の位置が設備図と合ったのは富田林（425個と426個）、
    #   合わなかったのは桂川土居（意匠図 412個・2.8m、設備図 510個・2.6m）で、図面だけでは見分けられない。
    #   消防の同意図など、設備の位置と確かめた図のときだけ sp_points_fixed=True にする。描かれた位置に置き、法令順守版は届かない所に足す
    sp_points: list = field(default_factory=list)
    sp_points_fixed: bool = False
    # 図面に「スプリンクラー設置なし」と書かれた室の名前（月寒 A-18: 防火区画の面積の表で、日配も含む冷蔵庫・冷凍庫9室）。
    #   落としどころ版はその室にヘッドを置かず、補助散水栓で包む。法令順守版は規則13条3項に書かれていない室なのでヘッドを置く
    sp_exclude: list = field(default_factory=list)
    sp_exclude_basis: str = ""
    sp_systems: int = 0                              # スプリンクラーの系統（流水検知装置）の数。0 なら、平面図の「末端試験弁（４系統）」の文字、なければ面積と防火区画から決める
    aux_points: list = field(default_factory=list)   # 図面の補助散水栓の位置 [[x, y]]。先に置き、足りない範囲だけ追加する
    # 床のピット（冷媒ピット・冷ケースピット）[{"name": "冷媒ピット", "depth": 0.35, "lines": [[[x, y], ...], ...]}]（depth は FL から底まで m、平面図座標 mm）。
    #   床下の排水管がピットの底のスラブの下を通れるかを点検する（月寒 A-33 FL-350）
    floor_pits: list = field(default_factory=list)
    fl_height: float = 0.0             # 1階の床の高さ [m]（設計GLから。0=0.15。月寒 S-08 は 0.10）
    drain_start_depth: float = 0.0     # 屋外排水の起点の管底深さ [m]（設計GLから。基礎梁の下を通す・構内の地盤が設計GLより低い等。0=標準）
    drain_start_note: str = ""         # その理由
    # 梁下通し: 排水管を基礎梁の孔ではなく梁の下に通す店の、基礎梁の下端の深さ [m]（設計GLから。構造図の基礎梁リスト。名古屋秋葉 S-21 FB1 は 0.35）。0=指定なし
    drain_under_beam: float = 0.0
    drain_under_beam_gap: float = 0.10   # 梁の下端から管の上端までの離れ [m]（捨てコンクリート・砕石の厚さ）
    # 梁下通しにする外壁の範囲 [[x0, y0, x1, y1], ...]（平面図座標 mm）。基礎梁が低い所・地盤が低い所だけのとき。空なら建物全体（日向日知屋: 13通りだけ。全体に当てると起点が 0.7m 深くなる）
    drain_under_beam_boxes: list = field(default_factory=list)
    existing_ac: bool = False          # 既存の空調（天井カセット・屋外機）を再利用する改修（GR大野城 1F「天カセの×はフサギ」）: 屋外機・冷媒配管を新設しない
    # 敷地境界線 [[x, y], ...]（平面図座標 mm。閉じた形。資料の範囲だけでもよい）: 屋外の桝・屋外機がはみ出していないかを点検する（今宿 A-11 屋根伏図）
    site_boundary: list = field(default_factory=list)
    # 外壁から屋外の汚水管・雨水桝までの離れ [m]。0=標準（rules.PERIM_OFFSET・RAIN_OFFSET）。敷地境界が近い店で狭める（今宿 1通側は約1.0〜1.9m）
    sewer_offset: float = 0.0
    rain_offset: float = 0.0
    # TRIALの店の雨水: "main"=外周の主管で桝をつないで放流先へ、"ditch"=竪樋ごとに桝を経て近くの側溝へ直結、""=標準（main。owner_std.rain_direct）
    #   放流先は site_points["rain"]（複数なら [[x, y], [x, y]]）。
    rain_route: str = ""
    # 外周の主管を使う店でも、この範囲 [[x0, y0, x1, y1], ...] にある竪樋は、すぐ外の側溝へ直結する（敷戸: 左の境界ぞいに落蓋側溝がある壁だけ直結で、ほかの壁は主管）
    rain_ditch_boxes: list = field(default_factory=list)
    # 設計GLより低い荷受場・トラックヤード [{"name": "荷受場", "box": [x0, y0, x1, y1], "gl": -0.85}]（平面図座標 mm、gl は床の高さ m）。
    #   屋外の汚水管がその床下を通るとき、管底の深さが足りるかを点検する（下関長府 A-09 GL-850）。
    #   box は床が実際に低い所だけにする。建物の外壁沿いの通路・荷受ステージ（FL-50 など）を含めると、そこを通る管を誤って浅いと数える（桂川土居）
    low_yards: list = field(default_factory=list)
    # 設計GLより低い屋外の地盤 [{"name": "左の外周", "box": [x0, y0, x1, y1], "gl": -0.9}]。配置図の計画高（GL-900 など）から読む。
    #   ここへ出る汚水管は、その地盤から起点の深さをとる（敷戸 機械-03 の桝1は、地盤 GL-0.90m で管底 GL-1.33m）。入れないと、管と桝が地面より上に出る
    low_grounds: list = field(default_factory=list)
    # 柱の基礎・杭頭 [[x, y, 半径 mm], ...]（平面図座標 mm。杭伏図・基礎伏図）: 床下の排水管と外壁の出口を、この円から離して引く。
    #   1柱1杭で杭頭に鋼管を巻く店は、柱の真下に管が通せない（雲南加茂 S-11・S-13: 半径325〜350、GL-0.35〜-1.32m）。残った当たりは点検に出す
    pile_caps: list = field(default_factory=list)
    site_assumed: str = ""             # site_points の位置が仮定のときの根拠（図には「仮」と書く）
    # 図面の指定のグリース阻集器の容量 [L]（関連工事区分表・特記。今宿 A-02 は 50L）。0=TRIALの実績の表
    gt_liter: float = 0.0
    # 平面詳細図・機器表に室ごとの容量があるとき {室名に含む語: L}。gt_liter（区分表の1つの値。下限として使う）より優先する
    gt_liters: dict = field(default_factory=dict)
    # 図面の種類: "law"=法令順守版（足りない所を足して描く）、"practice"=落としどころ版（過去の工事が収まった所に合わせ、足りない所は印を付ける）。
    #   空=これまでどおり（図面の指定のまま描き、点検で知らせる）。modes.py
    drawing_mode: str = ""
    # 屋根の上の冷凍機 [[x, y], ...]（平面図座標 mm）: そばに掃除用の給水20Aと消火器1本を置く（TRIAL標準。今宿 機械-04・06）
    roof_condensers: list = field(default_factory=list)
    # 給気の取入口の位置 {室名: [x, y]}（図面に描かれている店）。なければ室に近い側面の外壁
    oa_inlets: dict = field(default_factory=dict)
    # 最終桝から公共桝までの管が下をくぐる側溝・水路など [{"name": "南の側溝", "line": [[x, y], [x, y]], "bottom": 1.45}]（平面図座標 mm、bottom は外側の底の設計GLからの深さ m）。
    # 離れが小さければ知らせる（橿原豊田: 側溝の下が狭く、設備図は中継ポンプ槽だった）
    sewer_crossings: list = field(default_factory=list)
    # 所在地の都道府県（例: "奈良県"）。TRIAL の近畿の大きい店は、事務室と惣菜作業室の空調の値が他の地域と違う（owner_std.AC_KINKI）
    prefecture: str = ""
    # 売場と倉庫（自動のとき）の給気口を付けない範囲 [[x0, y0, x1, y1], ...]（平面図座標 mm）: 正面のポーチ・看板の壁・ガラス面・冷凍機の置場など（立面図で確かめる）
    shop_inlet_avoid: list = field(default_factory=list)
    # 意匠図の配置図・立面図に印がある、売場の給気口の位置 [[x, y], ...] と、作業室の天井内の有圧換気扇の位置 [[x, y], ...]（平面図座標 mm）。
    #   指定があれば過去の店の並びの代わりにこの位置を使う。給気口の数が計算の数と違うときは警告して自動の位置に戻す（関片倉 A-10 配置図）
    shop_inlets: list = field(default_factory=list)
    # True: 給気口の数が計算と違っても、印の位置をそのまま使う（図面優先）。落としどころ版は合計の風量を印の数で割り、
    #   法令順守版は計算の数に足りない分を同じ並びの近くに足す。施主の図面に「給気口」の文字か型番があり、印の読み違いがないと確かめた店だけ（新唐津 A-09 の6か所）
    shop_inlets_fixed: bool = False
    work_ceiling_fans: list = field(default_factory=list)
    # 倉庫の外壁の給気口 [[x, y, 風量 m3/h], ...]。指定すると、作業室と惣菜のフードの外気を倉庫・通路から入れ、売場からの送風機と惣菜の給気ファンを置かない
    #   （富田林 4,120×4、天理嘉幡 4,070×4）。None=自動（落としどころ版の温暖地の大きい店に付ける）、[]=付けない（名古屋秋葉・上熊本は売場から送風機）
    store_inlets: list | None = None
    # 外気を取り入れるデシカント空調がある店か。None=自動（図面に「デシカント」の文字があり、売場の有圧換気扇の印が1台以下の店）。
    #   落としどころ版の温暖地の大きい店では、売場の給気口を1か所にし、倉庫の給気口・天井内の換気扇・送風機を置かない（須恵旅石の竣工図。1店だけの根拠）
    desiccant: bool | None = None
    # 柱の通り芯 {"x": [...], "y": [...]}（平面図座標 mm、各3本以上）。図面の線から読めない店で、寸法線から入れる。スプリンクラーの割り付けに使う
    grid_lines: dict = field(default_factory=dict)
    # 空調ドレンの行き先: "sewer"=屋外の汚水桝（トラップ付き）、"rain"=雨水桝、""=図面に「空調ドレン接続用」の文字があれば汚水桝、なければ雨水桝
    ac_drain_to: str = ""
    # 関連工事区分表が TRIAL の標準と違う項目 [[区分, 項目名のパターン, 理由]]。上から順に当てる（今宿 A-02〜04: 空調は本工事、屋外排水は別途）
    kubun: list = field(default_factory=list)
    ac_units_note: str = ""            # ac_units の位置と能力が図面の記載でないときの根拠
    renovation: bool = False           # 既存建物の改修（伊勢崎 2026-12-17: 屋外排水を新設しにくいので GT は作業室ごとの室内型。機器表 GT-1〜3 室内）
    design_date: str = ""              # 意匠図のいちばん新しい日付 "YYYY-MM-DD"。TRIAL の大きい店は、時期で換気が違う（寒冷地は売場の排気扇、温暖地は喫煙室と倉庫の給気口。owner_std.is_cold_early・is_cold_six_fans・is_warm_early）
    cold_region: bool = False          # 寒冷地（給水の地下型水抜栓・凍結深度・SP不凍液の注記）
    water_depth: float = 0.0           # 図面に描かれた給水の埋設の深さ [m]（GLから管まで）。寒冷地の TRIAL は標準の 1.2m と深い方（花巻 A-09 は FL-750、機械-03 は1.2m）
    water_depth_note: str = ""         # その根拠
    roof_plan: str = ""                # 屋根伏図（JWW）: 竪樋の位置（雨水）
    sp_layout: str = ""                # SPの並べ方 "column"（柱の通り芯）/ "gondola"（ゴンドラ通路）。空なら rules.SP_LAYOUT
    frost_depth: float = 0.0           # 凍結深度 [m]（特定行政庁の値。屋外の埋設管はこれより深く）
    frost_depth_drain: float = -1.0    # 屋外埋設排水管の凍結深度 [m]（給水と違う場合。郡山八山田 機械-03: 給水1.2・排水0.3。負=frost_depth）
    shop_ceiling_h: float = 0.0        # 売場の平均天井高 [m]（仕上表にない場合。平均天井高算定表 A-07 等。0=ceiling_h）
    sewer_depth: float = 0.0           # 公設汚水桝の管底深さ [m]（0=配置図の桝リストから、なければ rules.SEWER_DEPTH）
    # 放流先・引込みの位置を図面座標(mm)で直接指定（PDFの開発図など配置図JWWで読めない資料から）:
    #   {"sewer": (x, y), "meter": (x, y), "rain": (x, y)}。配置図の読取り結果より優先
    #   "trackyard_pump": (x, y) は排水ポンプ槽、"meter_via": [(x, y), ...] は量水器から建物までの引込み管の経路の点
    #   （図面に経路があるときだけ。なければ最寄りの外壁から入り天井内を通す。桂川土居は屋外の回り道を推定で入れて外れた）、
    #   "sewer_via": [(x, y), ...] は建物の最終桝から公共桝までの経路の点（まっすぐ引くと隣地を通る店。天理嘉幡）
    #   "sewer_relay": (x, y) は汚水の中継ポンプ槽（公共桝が浅い店。外周の汚水を1台に集めて圧送する。関片倉・須恵旅石）。
    #   sewer_pits があるときは、行き先が "sewer" の桝をこの槽へ入れ、sewer_via を通って公共桝まで圧送する（嬉野 A-09）
    #   "tank": (x, y) は屋外の受水槽。平面図の「受水槽」の文字より優先する
    #   "trackyard_pit" と "trackyard_ditch": (x, y) は、側溝がヤードの床より深い店で、ピットから側溝へ自然流下で流すとき（都農。trackyard_pump の代わりに入れる）
    site_points: dict = field(default_factory=dict)
    # 公共桝の位置がどの図にもない店で、現況測量図の下水の人孔・桝の候補 [[x, y, ふたの高さ（設計GLからの m。下が負）, 名前], ...]。site_points に sewer がないときだけ使う。
    #   倉庫（荷受場）に近く、自然流下で届く深さの物を選ぶ（箕面森町: 敷地の反対側の「汚水」桝を選んで外れた。答えはトラック出入口側の、低い道路の人孔のそばに新設）
    sewer_candidates: list = field(default_factory=list)
    # 放流先までの屋外の汚水管を通さない範囲 [[x0, y0, x1, y1], ...]（平面図座標 mm）: 冷凍機置場の基礎、キュービクル、車路の勾配部分など、掘り返せない所
    sewer_avoid: list = field(default_factory=list)
    # sewer_depth が図の値ではなく仮定なら True。落としどころ版で、中継ポンプ槽にする余裕の線が変わる（rules.RELAY_MARGIN_ASSUMED）。None = site_assumed の文から判断
    #   放流先の人孔のふたの高さが測量図にあり、その地盤から約1.2m の浅い深さに仮定したときは False にする（敷戸: 仮定 GL-2.80m、答え GL-2.59m で自然流下。余裕 約0.4m）。その根拠（測量・ふた・地盤の高さ）を site_assumed に書く。書かれていなければ、False でも仮定として扱う（雲南加茂）。
    #   開発図に「場内管VUφ150」と自然流下の管が描かれていても、公共桝の深さの根拠にはならない（雲南加茂の答えは中継ポンプ槽と圧送100A）
    sewer_depth_assumed: bool | None = None
    sewer_pump: bool = False           # True = 公共桝に自然流下で届く計算でも、汚水を中継ポンプ槽に集めて圧送する（槽の位置はソフトが決める）
    # 量水器から建物までの給水引込み管 [A]（配置図・給水計画に口径があればその値。0=標準の50A）。量水器の口径とは別の値
    water_entry: int = 0
    # 配置図・屋外排水図に描かれた汚水桝 [{"no": 番号, "xy": [x, y], "to": 次の桝の番号 または "sewer"（公設桝）}]。
    #   あれば外周の環を使わず、この桝のつながりのとおりに屋外の汚水管を引く（花巻 A-09 の桝1〜27）。sewer_main は図面の主管の口径 [A]
    #   桝リストに高さがあれば "gl"（桝の天端・地盤の高さ）と "inv"（管底の高さ）を設計GLからの m で入れる（下が負）。
    #   gl は起点の深さの計算に使い、inv は図面の勾配の点検に使う（今宿 機械-03: 桝15〜18が逆勾配、19〜21が約1/400〜1/1000だった）
    #   建物の床下にある桝（三田 開発図: 倉庫の床下の M1〜M6）も入れてよい。beam_sleeves がある店では、近い器具の排水を外壁へ出さず、その桝へじかにつなぐ
    sewer_pits: list = field(default_factory=list)
    sewer_main: int = 0
    outdoor_yard: list = field(default_factory=list)   # 空調屋外機置場の線 [[x, y], ...]（平面図座標 mm）。TRIAL・物販の室ごとのパッケージで使う
    outdoor_yard_note: str = ""        # その根拠（図面名・記載）
    site_offset: list | None = None    # 配置図→平面図の平行移動 [dx, dy]（配置図座標 − 平面図座標, mm）。文字で重ならない図面用
    downspouts: list = field(default_factory=list)  # 竪樋・樋桝の位置 [(x, y)] を直接指定（配置図の「樋桝」を平面図座標へ変換したもの等）
    sp_loading: bool = True            # 荷受けステージ・トラックヤードにSPヘッド（屋内的用途で床面積に算入）。開放の庇下なら False
    # 基礎梁の貫通孔（構造図の地中梁貫通補強材一覧・床伏図）の位置 [(x, y)]（平面図座標 mm）。床下の排水はこの孔から外へ出す
    beam_sleeves: list = field(default_factory=list)
    beam_sleeves_note: str = ""        # 孔を提案した理由（構造図が届いていない等）
    beam_sleeves_proposed: bool = False   # True: beam_sleeves は構造図の指定ではなく設備側の提案（構造図に「設備図による」とある）
    # 同じ敷地で設備を共用する他の建物（ドリームホープ館: 浄化槽・井戸・受水槽をグロッサリア館と共用、578人槽）。
    # 各要素 {"name": 名前, "area": 延床m2, "use": "物販"|"飲食"|"事務所"|… または "n_per_m2": 人員算定の係数,
    #         "dfu": 合流する排水負荷（省略時は延床×0.15）, "join": [x, y]（平面図座標の合流点。省略時は浄化槽の人槽だけに足す）}
    site_buildings: list = field(default_factory=list)
    groundwater_gl: float = 0.0        # 地下水位 [m]（GLからの深さ。地盤調査報告書。0=不明）: これより深い槽の浮力・止水を注記
    soft_ground: bool = False          # 軟弱地盤（地盤改良・杭）: 建物と屋外の境の配管に可とう継手を注記
    septic_use: str = ""               # 浄化槽の人員算定の用途 "店舗"|"飲食"|"事務所"|…（JIS A 3302。空なら消防法の項から。rules.SEPTIC_N_PER_M2）
    septic_people: int = 0             # 浄化槽の処理対象人員（浄化槽の図・届出書にあるとき。0=面積から見込む）
    septic: bool = False               # 下水道処理区域外 → 汚水・雑排水の放流先は敷地内の合併浄化槽（site_points["sewer"] に位置）
    site_plan: str = ""                # 設備の配置図・外構図（JWW）: 公設汚水桝・量水器の位置
    fixture_table: str = ""            # 衛生器具表（機械設備図の器具表 JWW）: 室ごとの器具の種類と台数（推定より優先）
    finish_table: str = ""              # 内部仕上表（JWW/DXF/PDF）: 室ごとの天井高・備考（集水桝等）
    law_checklist: str = ""             # 法規チェックリスト（JWW/DXF）: 排煙・換気の方針を読み取る
    # 施主標準（"trial" = TRIAL店舗の標準。郡山八山田・草津矢橋の答え合わせから。owner_std.py）
    owner_standard: str = ""
    outdoor_drain_slope: float = 0.0   # 屋外の汚水管の最小勾配（配置図の注記。郡山八山田「1.7/100以上」→ 0.017。0=標準の1/100。図の文字と法規の確認表にもこの勾配が出る。1/100 より緩くすると「要確認」）
    spec_pdf: str = ""                  # 特記仕様書PDF（指定すると設備の有無を自動で読み取る）
    spec_pages: list = field(default_factory=list)

    def __post_init__(self):
        if any(len(p) != 3 or p[2] <= 0 for p in self.pile_caps):
            raise ValueError("pile_caps は [[x, y, 半径 mm], ...] の形で入れてください")
        for y in self.low_yards:
            if len(y.get("box") or []) != 4 or not -5 < y.get("gl", 0) < 0:
                raise ValueError('low_yards は {"name": "荷受場", "box": [x0, y0, x1, y1], "gl": -0.85} の形で、gl は設計GLからの高さをメートル（下が負）で入れてください')
        for y in self.low_grounds:
            if len(y.get("box") or []) != 4 or not -5 < y.get("gl", 0) < 0:
                raise ValueError('low_grounds は {"name": "左の外周", "box": [x0, y0, x1, y1], "gl": -0.9} の形で、gl は設計GLからの高さをメートル（下が負）で入れてください')
        if any(len(x) != 4 for x in self.rain_ditch_boxes):
            raise ValueError("rain_ditch_boxes は [[x0, y0, x1, y1], ...] の形で入れてください")
        for x in self.sewer_avoid:
            if len(x) != 4 or not (x[0] < x[2] and x[1] < x[3]):
                raise ValueError("sewer_avoid は [[x0, y0, x1, y1], ...] の形で、左下・右上の順に入れてください")
        if self.rain_route not in ("", "main", "ditch"):
            raise ValueError('rain_route は "main"（外周の主管でまとめる）か "ditch"（竪樋ごとに側溝へ直結）です')
        if ("trackyard_pit" in self.site_points) != ("trackyard_ditch" in self.site_points):
            raise ValueError("site_points の trackyard_pit（排水ピット）と trackyard_ditch（側溝）は、両方を入れてください")
        if "trackyard_pump" in self.site_points and "trackyard_ditch" in self.site_points:
            raise ValueError("トラックヤードの排水は、trackyard_pump（ポンプ）か trackyard_ditch（側溝へ自然流下）のどちらか一方を入れてください")
        if not 0 <= self.drain_under_beam < 5 or not 0 <= self.drain_under_beam_gap < 2:
            raise ValueError("drain_under_beam（基礎梁の下端の深さ）と drain_under_beam_gap はメートルで入れてください（例: 下端 GL-350 は 0.35）")
        if self.drain_under_beam_boxes and (not self.drain_under_beam or any(len(b) != 4 for b in self.drain_under_beam_boxes)):
            raise ValueError("drain_under_beam_boxes は [[x0, y0, x1, y1], ...] の形で、drain_under_beam（基礎梁の下端の深さ）と一緒に入れてください")
        if self.grid_lines and any(len(self.grid_lines.get(k) or []) < 3 for k in "xy"):
            raise ValueError("grid_lines は {\"x\": [...], \"y\": [...]} の形で、x・y とも3本以上入れてください")
        # TRIAL標準は局所給湯（作業室ごとの電気温水器。草津矢橋・郡山八山田の設備図）
        if (self.owner_standard or "").lower() == "trial" and self.hot_water == "auto":
            self.hot_water = "local"
        # 既存建物の改修は局所式の電気温水器（伊勢崎・グロッサリア館 機械-10 EH 2台。中央式の給湯機・配管を新設しない）
        if self.renovation and self.hot_water == "auto":
            self.hot_water = "local"

    @property
    def special_building(self) -> bool:
        return self.fire_use in SPECIAL_BUILDING_USES

    @property
    def vent_n3(self) -> bool:
        """令20条の2 の N の上限が 3m2/人 になる建物か（法28条3項）。"""
        return self.fire_use in VENT_N3_USES

    @property
    def septic_kind(self) -> str:
        """浄化槽の人員算定（JIS A 3302）の用途。フードコート等の複合用途は septic_use で指定する。"""
        return self.septic_use or {"3ロ": "飲食", "15": "事務所", "1ロ": "集会"}.get(self.fire_use, "店舗")

    @property
    def total_floors(self) -> int:
        return self.floors_above + self.floors_below

    def to_json(self, path):
        d = asdict(self)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)

    @classmethod
    def from_json(cls, path):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        floors = [FloorInfo(**x) for x in d.pop("floors", [])] or [FloorInfo()]
        if d.get("outdoor_unit_xy"):
            d["outdoor_unit_xy"] = tuple(d["outdoor_unit_xy"])
        return cls(floors=floors, **d)
