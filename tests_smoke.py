"""スモークテスト: python tests_smoke.py"""
import dataclasses, os, sys, subprocess, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from setsubi_draw import engine, output, requirements
from setsubi_draw.conditions import BuildingConditions, FloorInfo

d = tempfile.mkdtemp()
subprocess.check_call([sys.executable, "samples/make_sample.py", f"{d}/s.dxf"])

# 1フロア・小規模事務所: SP/消火栓/排煙は不要
r = engine.run(f"{d}/s.dxf")
assert len(r.plan.rooms) == 12, len(r.plan.rooms)  # 防火区画線で事務室が2分割
assert {"CW", "HW", "D", "V", "R", "OA", "EA"} <= set(r.routes)
assert not r.judgements["SP"].required and not r.judgements["SE"].required
assert not [w for w in r.warnings if "経路" in w]

# 12階建て事務所: 11階以上はSP、1階は屋内消火栓、排煙・竪穴区画・防火区画を検出
c = BuildingConditions(fire_use="15", floors_above=12, beam_depth=0.8, floors=[
    FloorInfo("12F", 12, f"{d}/s.dxf", 3.8), FloorInfo("1F", 1, f"{d}/s.dxf", 4.2)])
B = engine.run_building(c)
f12, f1 = B.floors
assert f12.judgements["SP"].required and "SP" in f12.routes
assert f1.judgements["FH"].required and "FH" in f1.routes
assert "SE" in f12.routes
assert any(p.kind == "防火区画" for p in f12.penetrations)
assert any(p.kind == "竪穴区画" for p in f12.penetrations)
assert f12.section, "梁下の納まりチェックが出ていない"
assert B.risers[-1]["排水立管"].startswith("100A")
files = output.export_all(B, f"{d}/out")
assert any(f.endswith("系統図.dxf") for f in files)

# 用途判定: (15)項は(1)項として扱わない
assert requirements._in("15", "1") is False and requirements._in("1イ", "1") is True

# 内部仕上表: 見出し「室名」「天井高」「備考」の列から室ごとの天井高を読む
from setsubi_draw import finish_table
T = [(-289, 256, "室名"), (82, 256, "天井高"), (189, 256, "備考"), (-326, 247, "１階"),
     (-311, 247, "冷蔵庫１"), (-247, 247, "既存(床)"), (84, 247, "3.00"), (189, 247, "集水桝設置"),
     (-311, 239, "機械室"), (-247, 239, "既存"), (84, 239, "直天"), (189, 239, "既存排水ピットあり"),
     (-311, 231, "ＷＣ（男）"), (-247, 231, "既存"), (84, 231, "2.40"),
     (-326, 223, "２階"), (-311, 223, "通路１"), (-247, 223, "既存"), (84, 223, "2.70")]
ft = finish_table.parse_texts(T)
assert ft.lookup("冷蔵庫1", 1).ceiling_h == 3.0 and ft.lookup("冷蔵庫1", 1).note == "集水桝設置"
assert ft.lookup("機械室", 1).direct and ft.lookup("WC男", 1).ceiling_h == 2.4
assert ft.lookup("通路1", 2).ceiling_h == 2.7 and ft.lookup("通路1", 2).floor == 2

# 換気: 法28条3項（N≦3）は劇場・集会場等だけ。物販の売場は N=10、寿司のフードは指定した店だけ
from setsubi_draw import design, outdoor, rules
from setsubi_draw.model import Room, Plan
from shapely.geometry import box, LineString
from types import SimpleNamespace as NS
assert not BuildingConditions(fire_use="4").vent_n3 and BuildingConditions(fire_use="1イ").vent_n3
assert BuildingConditions(fire_use="4").special_building          # 排煙の判定では特殊建築物のまま


def _vent(name, use, **kw):
    o = design.Options(sprinkler=False, owner="trial", **kw)
    ds, _ = design.design_rooms(NS(rooms=[Room(id=0, poly=box(0, 0, 30000, 10000), name=name, use=use)]), o)
    return ds[0]


assert _vent("売場", "shop").vent_req_m3h == 1800                  # 30×300/5（厚労省の指標 1人毎時30m3）
assert _vent("売場", "shop", vent_n3=True).vent_req_m3h == 3000    # 30×300/3
assert _vent("売場", "shop", shop_n=3.0).vent_req_m3h == 3000
assert requirements.hygiene_building(BuildingConditions(fire_use="4", total_area=3000))
assert not requirements.hygiene_building(BuildingConditions(fire_use="4", total_area=2999))
assert any("2-2. 1人毎時30m³" in x for x in output.report_lines(r, BuildingConditions()))
assert "#### 換気の根拠" in output.report_lines(r, BuildingConditions())
assert _vent("寿司作業室", "workroom").exhaust_m3h == 2520           # 一般換気 3.1回/h×300m2×2.7m だけ（フードは付けない）
assert [t[2] for t in _vent("生ごみ庫", "storage", ac_units=[{"room": "生ごみ庫", "x": 0, "y": 0, "kw": 5.6, "label": "RAC-1"}]).indoor_units] == [5.6]
assert _vent("寿司作業室", "workroom", sushi_hood_m3h=2560).exhaust_m3h > 2560

# 雨水横管（1/200、100mm/h）: 立て管の表ではなく横管の表で選ぶ
assert [outdoor.rain_size(a) for a in (100, 228, 297, 424, 600)] == [100, 125, 150, 150, 200]

# 浄化槽の人員算定の用途
assert BuildingConditions(fire_use="4").septic_kind == "店舗"
assert BuildingConditions(fire_use="16イ", septic_use="飲食").septic_kind == "飲食"

# 防火区画: L字の区画線・外形が区画線の端より外にある図面でも面に分ける
sq = box(0, 0, 60000, 40000)
L_ = [LineString([(1000, 20000), (30000, 20000)]), LineString([(30000, 20000), (30000, 3000)])]
assert sorted(round(p.area / 1e6) for p in engine._compartments(NS(outline=sq, fire_lines=L_))) == [600, 1800]

# 図面から写す条件（室の形・器具・換気扇・空調機・配管）と、吸い戻し・警戒区域・喫煙室の確認（名古屋秋葉）
from shapely.geometry import Point
import math
from setsubi_draw import analyze
assert analyze.classify_use("荷受けステージ") == "outdoor" and analyze.classify_use("ステージ") == "meeting"
F_ = FloorInfo(name="1F", level=1, path="samples/sample_office.dxf",
               room_polys=[{"name": "売場", "poly": [[0, 0], [60000, 0], [60000, 60000], [0, 60000]]},
                           {"name": "惣菜作業室", "poly": [[60000, 0], [70000, 0], [70000, 60000], [60000, 60000]]}],
               fixture_points=[[62000, 5000, "kitchen"], [65000, 30000, "floor_drain"], [66000, 50000, "hose"]])
c_ = BuildingConditions(fire_use="4", total_area=4200, owner_standard="trial", floors_above=1, floors=[F_],
                        vent_units=[{"room": "惣菜作業室", "x": 70000, "y": 30000, "m3h": 2100, "label": "F-1", "at": [65000, 20000]}],
                        ac_units=[{"room": "売場", "x": 0, "y": 30000, "kw": 25.0, "label": "A-1"}],
                        given_pipes=[{"sys": "D", "label": "D 取付管 φ40", "pts": [[-5000, 0], [-9000, 0]]}],
                        given_points=[[62000, 6000, "EH 電気瞬間湯沸器"]])
g_ = engine.run_building(c_).floors[0]
assert [x.name for x in g_.plan.rooms] == ["売場", "惣菜作業室"]
assert len(g_.routes["EA"]) == 1 and len(g_.routes["R"]) == 1
for o_ in g_.routes["OA"]:
    assert all(math.dist(o_.source, e_.source) >= rules.AIR_INTAKE_CLEAR - 1 for e_ in g_.routes["EA"])
assert g_.local_heaters == [] and [n for n, _ in g_.local_instant] == ["惣菜作業室"]
assert any("取付管 φ40" in w for w in g_.warnings)
ds_, tm_ = design.design_rooms(NS(rooms=[Room(id=0, poly=box(0, 0, 2000, 2000), name="喫煙室", use="rest")]),
                               design.Options(sprinkler=False, owner="trial", vent_units=[{"room": "喫煙室", "x": 0, "y": 0, "m3h": 800, "label": "F"}]))
assert not tm_["OA"] and any("0.2m/s" in w and "足りません" in w for w in ds_[0].warnings)
sq = box(0, 0, 60000, 40000)
assert engine._clear_point(NS(outline=sq), Point(30000, 0), [(30000, 0)])[0].distance(Point(30000, 0)) >= rules.AIR_INTAKE_CLEAR
# 荷捌き（外に開いた所）は屋外とみなし、給排気口は建物側の壁に付ける
from shapely.geometry import box as _bx
from setsubi_draw import router as _rt
_hall, _yard = NS(id=0, use="workroom", poly=_bx(0, 0, 10000, 10000)), NS(id=1, use="outdoor", poly=_bx(10000, 0, 15000, 10000))
_pl = NS(outline=_bx(0, 0, 15000, 10000), rooms=[_hall, _yard], beam_lines=[], fire_lines=[])
_w = engine._air_wall(_pl)
assert abs(_w.interpolate(_w.project(Point(9000, 5000))).x - 10000) < 50
_g = _rt.Grid(_pl, res=200.0)
_n = int((_g.cost == _rt.OUTSIDE).sum())
_g.open_yard(True)
assert int((_g.cost == _rt.OUTSIDE).sum()) > _n
_g.open_yard(False)
assert int((_g.cost == _rt.OUTSIDE).sum()) == _n
# 図に出す記号: 排水ポンプ槽・浄化槽は衛生図、量水器は給水の図
from setsubi_draw import output as _out
assert _out._src_visible(["PD-1 トラックヤード排水ポンプ槽"], ["D"]) and _out._src_visible(["量水器（配置図）"], ["CW"])
try:
    analyze.rooms_from_polys(NS(rooms=[], outline=None, texts=[]), [{"name": "a", "poly": [[0, 0], [5000, 0], [5000, 5000], [0, 5000]]},
                                                                  {"name": "b", "poly": [[4000, 0], [9000, 0], [9000, 5000], [4000, 5000]]}])
    raise SystemExit("室の重なりを見逃した")
except ValueError:
    pass
# 名古屋秋葉の答え合わせ: フード寸法・開放風量・作業室のパス・売場の給気口・細い公共桝の主管・室ごとの排水出口
from setsubi_draw import owner_std, store_air
assert [store_air.hood_m3h(*q) for q in ((1200, 1150), (2100, 750), (1190, 1050), (650, 550))] == [1500, 1710, 1350, 390]
h_ = store_air.hood_dims([(0, 0, "鮮魚作業室"), (500, 500, "換気フード"), (500, 300, "６５０ｘ５５００ｘＨ６００"), (9000, 0, "惣菜作業室"),
                          (9000, 500, "換気フード"), (9000, 300, "1200x1150xH600")])
assert (h_["鮮魚作業室"][0]["w"], h_["鮮魚作業室"][0]["d"], h_["鮮魚作業室"][0]["typo"]) == (650, 550, True)
assert (h_["惣菜作業室"][0]["w"], h_["惣菜作業室"][0]["typo"]) == (1200, False)
assert store_air.unit_m3h({"m3h": 3000, "open_air": True, "wall": True}) == 2400 and store_air.unit_m3h({"m3h": 800}) == 800
F2_ = FloorInfo(name="1F", level=1, path="samples/sample_office.dxf",
                room_polys=[{"name": "売場", "poly": [[0, 0], [60000, 0], [60000, 60000], [0, 60000]]},
                            {"name": "惣菜作業室", "poly": [[60000, 0], [70000, 0], [70000, 30000], [60000, 30000]]},
                            {"name": "青果作業室", "poly": [[60000, 30000], [70000, 30000], [70000, 60000], [60000, 60000]]}],
                fixture_points=[[62000, 5000, "kitchen"], [66000, 50000, "hose"], [66000, 45000, "floor_drain"]])
k_ = dict(fire_use="4", total_area=4200, owner_standard="trial", floors_above=1, floors=[F2_],
          vent_units=[{"room": "売場", "x": 0, "y": 5000, "m3h": 3000, "label": "FE-1", "wall": True, "open_air": True}])
g2_ = engine.run_building(BuildingConditions(**k_, given_pipes=[{"sys": "D", "label": "D 取付管 φ100", "pts": [[-5000, 0], [-9000, 0]]}])).floors[0]
src_ = [(k, n) for k, v in g2_.sources.items() for n in v]
assert any(n.startswith("パス") and abs(k[0] - 60000) < 500 for k, n in src_)
assert not any(t.room_id == 2 for rt in g2_.routes["OA"] for t in rt.terminals)      # 青果は外気取入口なし
oa_ = [rt for rt in g2_.routes["OA"] if rt.terminals and rt.terminals[0].room_id == 0]
assert oa_ and abs(sum(t.load for rt in oa_ for t in rt.terminals) - g2_.shop_oa_max) < 1
assert all(math.dist(rt.source, (0, 5000)) >= rules.AIR_INTAKE_CLEAR for rt in oa_)
assert all(t.room_id not in (1, 2) for rt in g2_.routes.get("V", []) for t in rt.terminals)   # 作業室に通気を付けない
assert engine._perim_min(BuildingConditions(**k_, given_pipes=[{"sys": "D", "label": "D 取付管 φ100", "pts": [[0, 0], [1, 0]]}])) == owner_std.SEWER_MAIN_MIN
# JWW の縦長の楕円（扁平率>1。上熊本 A-10）を DXF に書けること・形が変わらないこと
from setsubi_draw import jww_reader as jr_
d_ = jr_.JwwDoc(version=600, scales=[1.0] * 16)
d_.entities = [jr_.JEnt("arc", data=(10.0, 20.0, 5.0, 0.0, math.pi / 2, 0.3, 1.2, 0))]
el_ = [e for e in jr_.build_dxf(d_).modelspace() if e.dxftype() == "ELLIPSE"][0]
for th_, pt_ in zip((0.0, math.pi / 2), (el_.start_point, el_.end_point)):
    u_, v_ = 5 * math.cos(th_), 6 * math.sin(th_)
    assert math.dist((pt_.x, pt_.y), (10 + u_ * math.cos(0.3) - v_ * math.sin(0.3), 20 + u_ * math.sin(0.3) + v_ * math.cos(0.3))) < 1e-6
# テナントの厨房のフードは、離れた作業室の分にしない（上熊本 A-11）
h_ = store_air.hood_dims([(0, 0, "青果作業室"), (9000, 0, "ﾃﾅﾝﾄ厨房"), (9000, 500, "換気フード"), (9000, 300, "1250x1150xH600")])
assert list(h_) == ["テナント厨房"]
# fixture_points の "none" = 図面に器具がない室（推定の器具・配管を付けない。上熊本 休憩室2）
F3_ = FloorInfo(name="1F", level=1, path="samples/sample_office.dxf",
                room_polys=[{"name": "売場", "poly": [[0, 0], [60000, 0], [60000, 60000], [0, 60000]]},
                            {"name": "休憩室2", "poly": [[60000, 0], [70000, 0], [70000, 60000], [60000, 60000]]}])
for none_ in (False, True):
    F3_.fixture_points = [[65000, 5000, "none"]] if none_ else []
    g3_ = engine.run_building(BuildingConditions(fire_use="4", total_area=4200, owner_standard="trial", floors_above=1, floors=[F3_])).floors[0]
    assert any(t.room_id == 1 for rt in g3_.routes.get("CW", []) for t in rt.terminals) != none_
# fire_layers の "-1-F" は、名前が「区画ライン」の層でも防火区画として読まない（上熊本 A-10 は防煙垂壁が混ざる）
from setsubi_draw import io_input as io_
_doc = jr_.JwwDoc(version=600, scales=[1.0] * 16)
_doc.layer_names = {}
_read, _ents = jr_.read, jr_.entities_mm
_sq = [((0, 0), (9000, 0)), ((9000, 0), (9000, 9000)), ((9000, 9000), (0, 9000)), ((0, 9000), (0, 0))]
try:
    jr_.read = lambda *a, **k: _doc
    jr_.entities_mm = lambda *a, **k: iter([jr_.JEnt("line", data=(*a_, *b_), group=1, layer=3) for a_, b_ in _sq]
                                           + [jr_.JEnt("line", data=(0, 4000, 9000, 4000), group=1, layer=15)])
    n_ = [len(io_.load_jww("x.jww", ["1-3"], None, f_).fire_lines) for f_ in (["1-F"], ["1-F", "-1-F"])]
finally:
    jr_.read, jr_.entities_mm = _read, _ents
assert n_ == [1, 0], n_
# 売場の給気ファンと自動の点検: 釣り合わない・区画を通る・面積が合わないときに分かること（上熊本 試行2）
F4_ = FloorInfo(name="1F", level=1, path="samples/sample_office.dxf",
                room_polys=[{"name": "売場", "poly": [[0, 0], [60000, 0], [60000, 60000], [0, 60000]]},
                            {"name": "倉庫", "poly": [[60000, 0], [70000, 0], [70000, 60000], [60000, 60000]]}],
                fire_polylines=[[[60000, 0], [60000, 60000]]])
k4_ = dict(fire_use="4", total_area=4200, owner_standard="trial", floors_above=1, floors=[F4_], area_check={"売場": 3600, "倉庫": 700},
           supply_fans=[{"room": "売場", "x": 70000, "y": 30000, "to": [58000, 30000], "m3h": 22000, "label": "FS-1"}])
def _chk(**k):
    r_ = engine.run_building(BuildingConditions(**k4_, **k)).floors[0]
    return r_, {b: d for a, b, c, d in r_.checks}
r4_, c4_ = _chk()
assert r4_.shop_oa_m3h == 22000 and any(p.system == "OA" for p in r4_.penetrations)
assert c4_["給気と排気の釣り合い"] == "×" and c4_["売場 の面積"] == "○" and c4_["倉庫 の面積"] == "×"
c5r_, c5_ = _chk(vent_units=[{"room": "売場", "x": 0, "y": 5000 + 3000 * i, "m3h": 2700, "label": f"EF-{i}", "wall": True, "assumed": True} for i in range(7)])
# 売場に有圧換気扇がある TRIAL の店は、倉庫へ外気を入れず売場から送風機で送る（名古屋秋葉・上熊本）
assert sum(n.startswith("FE 送風機") for v in c5r_.sources.values() for n in v) == 4 and [d.exhaust_m3h for d in c5r_.designs if d.room.name == "倉庫"] == [2600]
assert c5_["給気と排気の釣り合い"] == "○" and c5_["売場の外気（1人毎時30m³の指標）"] == "○"
# 上熊本の答えで決めた値: 作業室の空調の能力とグリース阻集器の容量
from setsubi_draw import owner_std as os_
assert os_.gt_liter("精肉作業室") == 65 and os_.gt_liter("寿司作業室＋鮮魚作業室") == 80 and os_.gt_liter("惣菜作業室") == 100
assert os_.ac_kw("精肉作業室", 66.4) == 14.0 and os_.ac_kw("鮮魚作業室", 47.1) == 12.5 and os_.ac_kw("寿司作業室", 23.6) == 4.0 and os_.ac_kw("生ごみ庫", 18.4) == 5.6
# ヘッドの水平距離（施行令12条2項2号イ・施行規則13条の2第3項）: 標準型は表の値、高感度型は X・r
from setsubi_draw import rules as ru_
assert [ru_.sp_distance(*a_) for a_ in (("fireproof", False), ("other", False), ("fireproof", True), ("other", True), ("fireproof", True, 2.8), ("other", True, 2.8))] \
    == [2.3, 2.1, 2.6, 2.34, 2.8, 2.52]
# 法規の確認表: 高感度型の個数、桝の間隔（下水道法施行令8条8号）、消防用水・無窓階のしきい値
from types import SimpleNamespace as NS_
from setsubi_draw import laws as la_
assert [ru_.sp_simultaneous("4", r_) for r_ in (0, 2.6, 2.8)] == [15, 12, 11] and ru_.sp_simultaneous("15", 2.6) == 8
_net = lambda segs_, pits_: NS_(routes={"D": [NS_(terminals=[], segments=segs_)]}, sources={p_: ["屋外桝"] for p_ in pits_})
assert la_.drain_spacing(_net([((0, 0), (30000, 0), "D 150A 1/100")], [(0, 0), (30000, 0)])) == [(30.0, 18.0)]
assert la_.drain_spacing(_net([((0, 0), (30000, 0), "D 150A 1/100")], [(0, 0), (15000, 0), (30000, 0)])) == []
l5_ = {a_: d_ for a_, _, _, d_ in la_.run(c5r_, BuildingConditions(**dict(k4_, site_area=25000, window_check=[4200, 139])))}
assert l5_["消防法施行規則 5条の5"] == "×" and l5_["消防法施行令 27条"] == "対象外" and all(a_.split(" ")[0].split("・")[0] in la_.LAWS for a_ in l5_)
# おいらせの答えで決めた値: 換気の回数、寒冷地の給水の深さとヒーター、給気口は建物全体の排気と釣り合う、孔は1つに1本
assert os_.ach_m3h("従業員トイレ(男)", 8.5, 2.4) == (210, 10) and os_.ach_m3h("トイレ前通路", 20, 3.0) is None
F6_ = FloorInfo(name="1F", level=1, path="samples/sample_office.dxf",
                room_polys=[{"name": "売場", "poly": [[0, 0], [60000, 0], [60000, 60000], [0, 60000]]},
                            {"name": "従業員トイレ(男)", "poly": [[60000, 0], [64000, 0], [64000, 3000], [60000, 3000]]},
                            {"name": "鮮魚作業室", "poly": [[60000, 3000], [70000, 3000], [70000, 30000], [60000, 30000]]}],
                fixture_points=[[62000, 1000, "wc_tank"], [66000, 9000, "sump"], [66000, 25000, "sump"]])
c6_ = BuildingConditions(fire_use="4", total_area=4200, owner_standard="trial", floors_above=1, floors=[F6_], cold_region=True, frost_depth=0.6, frost_depth_drain=0.3,
                         beam_sleeves=[[70000, 1000], [70000, 10000], [70000, 26000]],
                         vent_units=[{"room": "売場", "x": 0, "y": 5000 + 6000 * i, "m3h": 2400, "label": f"EF-{i}", "wall": True} for i in range(3)]
                         + [{"room": "鮮魚作業室", "x": 70000, "y": 20000, "m3h": 0, "label": "FEK-1", "at": [66000, 20000], "hood": [650, 550]}])
r6_ = engine.run_building(c6_).floors[0]
assert c6_.frost_depth == 1.2 and engine._frost_drain(c6_) == 0.3
assert any(n.startswith("電気ヒーター 2.5kW") for v in r6_.sources.values() for n in v)
q6_ = {d.room.name: d.exhaust_m3h for d in r6_.designs}
assert q6_["鮮魚作業室"] == 390 + math.ceil(os_.VENT_ACH_WORK * 270 * 2.7 / 10) * 10, q6_
assert [d_ for a_, b_, _, d_ in r6_.checks if b_ == "給気と排気の釣り合い"] == ["○"]
n6_ = sum(n.startswith("EA 作業室天井内") for v in r6_.sources.values() for n in v)
assert n6_ and abs(r6_.shop_oa_m3h - sum(q6_.values())) < 1 and abs(r6_.shop_oa_max - r6_.shop_oa_m3h - n6_ * os_.WORK_CEILING_EA) < 1
assert len({p for p, v in r6_.sources.items() if "外壁貫通" in v}) == 3
# 汚水桝: 構造図の基礎梁の孔のうち、管が前を通る孔に桝を置く（1m以内の孔は1つ、管の先の孔には置かない、設備側で提案した孔は数えない）
from setsubi_draw import outdoor as od_
from shapely.geometry import LinearRing
rg9_ = od_.Ring(LinearRing([(0, 0), (60000, 0), (60000, 40000), (0, 40000)]))
sp9_ = od_._spare_holes(rg9_, [(10000, 0), (18000, 0), (18900, 0), (25000, 0), (39500, 0), (50000, 0)], [10000, 40000])
assert sp9_ == [18000, 25000, 50000], sp9_
pit9_ = lambda h_: {(round(x_), round(y_)) for x_, y_ in od_.gravity_net(None, rg9_, 40000, [(10000, 5)], trunk=True, min_size=150, pit_gap=13.0, holes=h_)[1]}
assert pit9_(None) == {(10000, 0), (20000, 0), (30000, 0)} and pit9_(sp9_) == {(10000, 0), (18000, 0), (25000, 0), (32500, 0)}, (pit9_(None), pit9_(sp9_))
assert engine._given_holes(BuildingConditions(fire_use="4", beam_sleeves=[[1, 2]])) == [(1, 2)] and engine._given_holes(BuildingConditions(fire_use="4", beam_sleeves=[[1, 2]], beam_sleeves_proposed=True)) == []
# 消火器: 置いた位置のままで、床のどこからも縦横に歩いて EXT_WALK_PLAN 以内。火を使う調理の室には中に1本
from setsubi_draw import analyze as an_
from setsubi_draw.model import Plan as Plan_
pl_ = Plan_([], [], [])
an_.rooms_from_polys(pl_, [{"name": "売場", "poly": [[0, 0], [50000, 0], [50000, 40000], [0, 40000]]},
                           {"name": "惣菜作業室", "poly": [[50000, 0], [58000, 0], [58000, 6000], [50000, 6000]]},
                           {"name": "倉庫", "poly": [[50000, 6000], [58000, 6000], [58000, 40000], [50000, 40000]]}])
e_ = engine._extinguisher_points(pl_.rooms, ru_.EXT_WALK_PLAN * 1000)
far_ = max(min(abs(x_ - a_) + abs(y_ - b_) for a_, b_ in e_) for x_ in range(500, 58000, 1000) for y_ in range(500, 40000, 1000))
assert far_ <= ru_.EXT_WALK_PLAN * 1000 and 8 <= len(e_) <= 16, (far_, len(e_))
assert any(50000 < a_ < 58000 and 0 < b_ < 6000 for a_, b_ in e_), e_
# 花巻 A-09: 図面の汚水桝のつながりのとおりに引く。給水の深さは図面と寒冷地の標準の深い方。吐出口が荷捌きの外側の外壁ならそこまで引く
F7_ = FloorInfo(name="1F", level=1, path="samples/sample_office.dxf",
                room_polys=[{"name": "売場", "poly": [[0, 0], [60000, 0], [60000, 30000], [0, 30000]]},
                            {"name": "惣菜作業室", "poly": [[60000, 0], [70000, 0], [70000, 15000], [60000, 15000]]},
                            {"name": "倉庫", "poly": [[60000, 15000], [70000, 15000], [70000, 30000], [60000, 30000]]},
                            {"name": "荷捌き(トラックヤード)", "poly": [[70000, 0], [82000, 0], [82000, 15000], [70000, 15000]]}],
                fixture_points=[[62000, 3000, "sump"]])
c7_ = BuildingConditions(fire_use="4", total_area=2280, owner_standard="trial", floors_above=1, floors=[F7_], cold_region=True, frost_depth=0.6,
                         water_depth=0.6, sewer_main=100, sewer_depth=1.0, site_points={"sewer": [85000, -2000], "meter": [-5000, -3000]},
                         beam_sleeves=[[65000, 0]],
                         sewer_pits=[{"no": 1, "xy": [65000, -2000], "to": 2}, {"no": 2, "xy": [76000, -2000], "to": "sewer"}],
                         vent_units=[{"room": "惣菜作業室", "x": 82000, "y": 5000, "m3h": 0, "label": "FEK-1", "at": [65000, 9000], "hood": [2100, 750]},
                                     {"room": "売場", "x": 0, "y": 5000, "m3h": 2400, "label": "EF-1", "wall": True}])
r7_ = engine.run_building(c7_).floors[0]
assert c7_.frost_depth == c7_.water_depth == 1.2 and [(n, t_) for n, t_, _, _ in r7_.pit_table] == [(1, 2), (2, "sewer")]
assert any(abs(rt.source[0] - 82000) < 300 and abs(rt.source[1] - 5000) < 1 for rt in r7_.routes["EA"])
assert all(-1 <= t_.x <= 60000 for rt in r7_.routes["OA"] for t_ in rt.terminals if t_.label == "給気口")
# 富田林: 給気口を正面のポーチ・看板の壁に付けない（建物条件 shop_inlet_avoid）
in7_ = lambda r_: [rt.source for rt in r_.routes["OA"] for t_ in rt.terminals if t_.label == "給気口"]
x7_, y7_ = zip(*in7_(r7_))
av7_ = [min(x7_) - 100, min(y7_) - 100, max(x7_) + 100, max(y7_) + 100]
i7_ = in7_(engine.run_building(dataclasses.replace(c7_, shop_inlet_avoid=[av7_])).floors[0])
assert len(i7_) == len(x7_) and not any(av7_[0] <= x_ <= av7_[2] and av7_[1] <= y_ <= av7_[3] for x_, y_ in i7_), i7_
# 花巻の答えで決めた値（おいらせの機器表とも同じ）: 客用便所・居室の換気、換気扇のない室、排水桝、流水検知装置のまとめ方
assert (os_.ach_m3h("客用トイレ(女)", 17.1, 2.4)[0], os_.ach_m3h("客用トイレ(男)", 17.0, 2.4)[0]) == (650, 650)
assert [os_.rate_m3h(n_, a_)[0] for n_, a_ in (("休憩室", 54.2), ("休憩室", 53.9), ("事務室", 37.0), ("事務室", 35.5), ("テナント事務室", 7.6))] == [220, 220, 190, 190, 70]
assert [d.exhaust_m3h for d in r7_.designs if d.room.name == "倉庫"] == [0] and any(n.startswith("DT-2") for v in r7_.sources.values() for n in v)
room_ = lambda i_, a_: NS_(id=i_, area_m2=a_, poly=box(i_ * 10000, 0, i_ * 10000 + 10000, 10000))
zone_ = lambda *a_: sorted(sum(a_[i_] for i_ in {t_.room_id for t_ in b_}) for b_ in engine._pack_zones(NS_(rooms=[room_(i_, v_) for i_, v_ in enumerate(a_)]), [[NS_(room_id=i_)] for i_ in range(len(a_))]))
assert zone_(1937, 1827, 1140) == [1937, 2967] and len(zone_(1040, 2562, 1586)) == 3 and len(zone_(2090, 1774, 1350)) == 3
# 今宿（小型店）: 冷蔵庫のドレンは隣の作業室の出口へまとめる。阻集器の出口は入口より細くしない。敷地境界・仮の放流先・工事区分・厨房図の接続点
import re
F8_ = FloorInfo(name="1F", level=1, path="samples/sample_office.dxf",
                room_polys=[{"name": "売場", "poly": [[0, 0], [40000, 0], [40000, 25000], [0, 25000]]},
                            {"name": "鮮魚作業室", "poly": [[40000, 0], [50000, 0], [50000, 12000], [40000, 12000]]},
                            {"name": "鮮魚冷蔵庫", "poly": [[40000, 12000], [50000, 12000], [50000, 16000], [40000, 16000]]},
                            {"name": "倉庫", "poly": [[40000, 16000], [50000, 16000], [50000, 25000], [40000, 25000]]}],
                fixture_points=[[43000, 8000, "sump"], [46000, 8000, "sump"], [46000, 11500, "cold_drain"], [44000, 13000, "cold_drain"]])
k8_ = dict(fire_use="4", total_area=1250, owner_standard="trial", floors_above=1, floors=[F8_], gt_liter=50, sewer_offset=0.5, rain_offset=0.7,
           site_points={"sewer": [52000, -3000], "meter": [-3000, -3000]}, site_assumed="試験",
           given_points=[[45000, 6000, "EH 電気瞬間湯沸器 40kW"]], downspouts=[[10000, 0]], kubun=[["本工事", "冷媒|空調ドレン|空調|PAC", "試験"]])
box8_ = lambda m_: [[-m_, -m_], [50000 + m_, -m_], [50000 + m_, 25000 + m_], [-m_, 25000 + m_]]
r8_ = engine.run_building(BuildingConditions(**k8_, site_boundary=box8_(6000))).floors[0]
chk8_ = lambda r_: [d_ for _, b_, _, d_ in r_.checks if b_.startswith("敷地境界からはみ出す")]
assert chk8_(r8_) == ["○"] and chk8_(engine.run_building(BuildingConditions(**k8_, site_boundary=box8_(300))).floors[0]) == ["×"]
nm8_ = [n for v in r8_.sources.values() for n in v]
col8_ = [t for rt in r8_.routes["D"] for t in rt.terminals if "冷蔵庫" in (t.label or "")]
assert len(col8_) == 2 and any({"GT出口", "冷蔵庫の排水立上り"} <= {t.label for t in rt.terminals} for rt in r8_.routes["D"]), [(rt.source, [t.label for t in rt.terminals]) for rt in r8_.routes["D"]]
assert any("GT" in n and "80型・実容量75L" in n for n in nm8_) and any("公設汚水桝" in n and "仮" in n for n in nm8_) and "量水器（位置は仮）" in nm8_ and r8_.ac_package_main
# GT の置き方: TRIAL は指定がなければ室内（2026-12-23 決定）、TRIAL 以外は屋外1台、図面の指定（gt_outdoor・gt_indoor）が標準より優先
def _gt_o(**kw):
    return engine._gt_outdoor(BuildingConditions(**kw), NS(texts=[], other_texts=[], rooms=[]), {0}, NS(warnings=[]))
assert [_gt_o(owner_standard="trial"), _gt_o(owner_standard="trial", gt_outdoor=True), _gt_o(owner_standard="trial", cold_region=True)] == [False, True, False]
assert [_gt_o(), _gt_o(gt_indoor=True), _gt_o(cold_region=True), _gt_o(renovation=True), _gt_o(renovation=True, raised_floor=True)] == [True, False, False, False, True]
assert any("TRIAL の標準で作業室ごとの室内型" in w for w in r8_.warnings)
gt8_ = next(p for p, v in r8_.sources.items() if any(n.startswith("GT ") for n in v))
assert all(int(re.search(r"D (\d+)A", s_[2]).group(1)) >= 100 for rt in r8_.routes["D"] for s_ in rt.segments if any(t.label == "GT出口" for t in rt.terminals) and math.dist(s_[0], gt8_) < 150)   # 阻集器から出る管（s_[0] が上流）。近くで合流する冷蔵庫の枝は見ない
assert r8_.local_instant == [("鮮魚作業室", "電気湯沸器（瞬間式 40kW）")], r8_.local_instant
# 梁下通し: 管の上端は基礎梁の下端＋離れより深い。100A なら 0.35+0.10+0.114。孔の指定があれば孔を優先。図面の桝が浅ければ × を出す
assert round(od_.under_beam_depth(100, 0.35, 0.10), 3) == 0.564
try:
    BuildingConditions(fire_use="4", drain_under_beam=350); raise SystemExit("mm の入力を止めていない")
except ValueError:
    pass
kb_ = dict(fire_use="4", total_area=2280, owner_standard="trial", floors_above=1, floors=[F7_], drain_under_beam=0.35, site_points={"sewer": [85000, -2000], "meter": [-5000, -3000]})
ub_ = lambda r_: [d_ for _, b_, _, d_ in r_.checks if b_.startswith("排水が基礎梁の下")]
b1_ = engine.run_building(BuildingConditions(**kb_)).floors[0]
assert any("梁下通し 100A 管底 GL-0.56m以深" in n for v in b1_.sources.values() for n in v) and ub_(b1_) == ["○"]
assert any("起点の管底は設計GL-0.56m" in w for w in b1_.warnings), [w for w in b1_.warnings if "起点" in w]
b2_ = engine.run_building(BuildingConditions(**kb_, drain_start_depth=0.89, drain_start_note="構内道路の土かぶり")).floors[0]
assert any("設計GL-0.89m としました（構内道路の土かぶり）" in w for w in b2_.warnings)
b3_ = engine.run_building(BuildingConditions(**kb_, beam_sleeves=[[65000, 0]])).floors[0]
assert ub_(b3_) == [] and any("両方が指定" in w for w in b3_.warnings)
pp_ = lambda i_: [{"no": 1, "xy": [65000, -2000], "to": 2, "inv": i_}, {"no": 2, "xy": [76000, -2000], "to": "sewer", "inv": i_ - 0.2}]
assert [ub_(engine.run_building(BuildingConditions(**kb_, sewer_pits=pp_(i_), drawing_mode="practice")).floors[0]) for i_ in (-0.45, -0.7)] == [["×"], ["○"]]
# 今宿の答えで決めた値: 小型店（延べ3,000m2未満）だけ別の値、阻集器の容量の決め方、正面を避ける排気口、屋根の冷凍機、図面の桝の勾配の点検
assert (os_.ach_m3h("客用トイレ(女)", 12.7, 2.5, True)[0], os_.ach_m3h("客用トイレ(男)", 10.04, 2.5, True)[0]) == (320, 260)
assert [os_.ac_kw(n_, a_, True) for n_, a_ in (("倉庫①", 132.2), ("倉庫②", 61.4), ("鮮魚作業室", 28.9), ("精肉作業室", 22.7), ("惣菜作業室", 35.1), ("休憩室", 16.8),
                                               ("事務室", 15.8), ("青果作業室", 12.6), ("生ごみ庫", 11.1), ("寿司作業室", 10.1))] == [14, 7.1, 7.1, 5, 14, 3.6, 3.6, 2.2, 2.5, 2.5]
assert os_.ac_kw("倉庫", 500) is None and os_.gt_liter("精肉作業室", 50) == 65 and os_.gt_liter("精肉作業室", 100) == 100 and os_.gt_liter("精肉作業室", 100, {"精肉": 50}) == 50
F9_ = FloorInfo(name="1F", level=1, path="samples/sample_office.dxf",
                room_polys=[{"name": "店舗", "poly": [[0, 0], [30000, 0], [30000, 40000], [0, 40000]]},
                            {"name": "風除室", "poly": [[20000, 40000], [30000, 40000], [30000, 46000], [20000, 46000]]},
                            {"name": "青果作業室", "poly": [[4000, 40000], [12000, 40000], [12000, 46000], [4000, 46000]]},
                            {"name": "青果冷蔵庫", "poly": [[12000, 40000], [20000, 40000], [20000, 46000], [12000, 46000]]},
                            {"name": "倉庫①", "poly": [[0, 40000], [4000, 40000], [4000, 46000], [0, 46000]]},
                            {"name": "倉庫②", "poly": [[0, -4000], [30000, -4000], [30000, 0], [0, 0]]}],
                fixture_points=[[8000, 43000, "sump"]])
k9_ = dict(fire_use="4", total_area=1700, owner_standard="trial", floors_above=1, floors=[F9_], roof_condensers=[[15000, 20000]], sewer_depth=1.0,
           site_points={"sewer": [-2000, 60000], "meter": [-3000, 50000]},
           sewer_pits=[{"no": 1, "xy": [15000, 47000], "to": 2, "inv": -0.3, "gl": 0.4}, {"no": 2, "xy": [-2000, 47000], "to": "sewer", "inv": -0.25}],
           vent_units=[{"room": "店舗", "x": 30000, "y": y_, "m3h": 0, "label": "FE-1", "wall": True, "assumed": True} for y_ in (10000, 20000)])
r9_ = engine.run_building(BuildingConditions(**k9_)).floors[0]
nm9_ = [(p, n) for p, v in r9_.sources.items() for n in v]
q9_ = {d.room.name: d for d in r9_.designs}
assert q9_["店舗"].exhaust_m3h == 6000 and q9_["倉庫①"].exhaust_m3h == q9_["倉庫②"].exhaust_m3h == 0
hot9_ = sorted(n.split("換気扇 ")[1].split("m3")[0] for p, n in nm9_ if n.startswith("EA 作業室天井内"))
assert "1000" in hot9_ and any("消火器 1 本" in w and "屋根の冷凍機" in w for w in r9_.warnings) and "1490" in hot9_ and all(p[1] < 45900 or p[0] < 100 for p, n in nm9_ if n.startswith("EA 作業室天井内")), hot9_
assert all(rt.source[1] < 45900 for rt in r9_.routes["EA"]), [rt.source for rt in r9_.routes["EA"]]      # 正面（風除室の並び）に排気口を出さない
assert sum(u_[2] == 14 for u_ in q9_["店舗"].indoor_units) == 1 and q9_["倉庫①"].indoor_units
assert sum("エアー搬送" in n for _, n in nm9_) == 3 and any("屋根の冷凍機" in n for _, n in nm9_) and r9_.local_heaters == []
assert any("屋根の冷凍機" in t.label for rt in r9_.routes["CW"] for t in rt.terminals)
assert [d_ for _, b_, c_, d_ in r9_.checks if b_.startswith("図面の桝リスト") and "桝1→2 逆勾配" in c_] == ["×"]
assert r9_.pit_table[0][3] < r9_.pit_table[1][3]
# 下関長府: 荷受場（GL-0.85m）の床下を通る汚水管の深さの点検と、隣の掃除用具庫に掃除流しが描かれた店の客用トイレ
from setsubi_draw import selfcheck as sc_
sg12_ = [((0, 0), (0, 30000), "D 150A 1/100"), ((0, 30000), (40000, 30000), "D 150A 1/100"), ((40000, 30000), (40000, 0), "D 150A 1/100"), ((40000, 0), (45000, 0), "D 150A 接続")]
R12_ = lambda st_: NS_(sewer_profile=(st_, 0.01), routes={"D": [NS_(source=(40000, 0), segments=sg12_)]}, sources={(40000, 0): ["最終桝（汚水）"]})
yd12_ = [{"name": "荷受場", "box": [10000, 25000, 20000, 35000], "gl": -0.85}]
(n12_, v12_, q12_, d12_), = sc_._low_yard_sewers(R12_(0.5), yd12_)
assert (n12_, round(v12_, 3), round(q12_, 3), round(d12_, 3)) == ("荷受場", 0.9, 1.55, 60.0), (v12_, q12_, d12_)
assert not sc_._low_yard_sewers(R12_(0.5), [dict(yd12_[0], box=[10000, 0, 20000, 10000])]) and not sc_._low_yard_sewers(R12_(0.5), [])
# 梁の下を通した深い出口（GL-1.31m）が荷受場の上流にあれば、その深さから数える（10m 先で 1.31+0.10+0.30）
sd12_ = R12_(0.5); sd12_.sewer_deep = [((0, 0), 1.31)]
assert abs(sc_._low_yard_sewers(sd12_, yd12_)[0][1] - 1.71) < 0.005 and abs(sc_._low_yard_sewers(R12_(0.5), yd12_)[0][1] - 0.9) < 0.005
try:
    BuildingConditions(low_yards=[{"box": [0, 0, 1, 1], "gl": -850}])
    raise AssertionError("low_yards の単位の誤りを見逃した")
except ValueError:
    pass
rp12_ = [dict(q_, name={"青果冷蔵庫": "客用トイレ(男)", "風除室": "掃除用具庫"}.get(q_["name"], q_["name"])) for q_ in F9_.room_polys]
for mp_, want_ in (([[25000, 43000, "mop"]], ["掃除用具庫"]), ([], ["客用トイレ(男)"])):
    f12_ = dataclasses.replace(F9_, room_polys=rp12_, fixture_points=[[8000, 43000, "sump"], [16000, 43000, "urinal"]] + mp_)
    r12_ = engine.run_building(BuildingConditions(**{**k9_, "floors": [f12_], "sewer_pits": []})).floors[0]
    assert [q_.name for q_ in r12_.plan.rooms if q_.name != "店舗" and any(x_.kind == "mop" for x_ in q_.fixtures)] == want_, mp_
# 図面の種類（drawing_mode）: 法令順守版は足りない所を足し、落としどころ版は図面のまま残して印を付ける。空ならこれまでどおり
from setsubi_draw import modes as mo_
assert [mo_.shop_inlets(a_, u_) for a_, u_ in ((4184.6, 2810), (5992.8, 3010), (3775.5, 3200), (3633.3, 3200), (1487.0, 2250), (4245.2, 3200))] == [(6, 2810), (8, 3010), (5, 3200), (5, 3200), (3, 2250), (5, 3550)]      # 過去の店の答えの数
k9_["vent_units"] = [{"room": "店舗", "x": 30000, "y": y_, "m3h": 1000, "label": "FE-1", "wall": True} for y_ in (10000, 20000)]
k9_["sewer_depth"] = 1.2
k9_["sewer_pits"] = [{"no": 1, "xy": [15000, 47000], "to": 2, "inv": -0.3, "gl": 0.4}, {"no": 2, "xy": [-2000, 47000], "to": "sewer", "inv": -0.25}]
m9_ = {m_: engine.run_building(BuildingConditions(**k9_, drawing_mode=m_)).floors[0] for m_ in ("law", "practice")}
shop9_ = {m_: next(d for d in r_.designs if d.room.name == "店舗") for m_, r_ in m9_.items()}
ck9_ = {m_: {b_: d_ for _, b_, _, d_ in r_.checks} for m_, r_ in m9_.items()}
assert len(shop9_["practice"].vent_units) == 2 and len(shop9_["law"].vent_units) > 2 and m9_["law"].marks == []
assert ck9_["law"]["売場の外気（1人毎時30m³の指標）"] == "○" and ck9_["practice"]["売場の外気（1人毎時30m³の指標）"] == "×"
assert ck9_["law"]["汚水管の勾配（1/100以上。下水道法施行令8条5号）"] == "○" and any("逆勾配 50mm" in t_ for *_, t_ in m9_["practice"].marks)
assert sum(t.label == "給気口" for rt in m9_["practice"].routes["OA"] for t in rt.terminals) == 3
assert any("逆勾配" in l_ for rt in m9_["practice"].routes["D"] for *_, l_ in rt.segments) and not any("逆勾配" in l_ for rt in m9_["law"].routes["D"] for *_, l_ in rt.segments)
assert [abs(v_) for *_, v_ in m9_["practice"].pit_table] == [0.3, 0.25] and "申請・施工には使わない" in mo_.title(BuildingConditions(drawing_mode="practice"), "図")
assert "落としどころ版" in "".join(output.report_lines(m9_["practice"], BuildingConditions(**k9_, drawing_mode="practice"))) and mo_.title(BuildingConditions(), "図") == "図"
sp9_ = {m_: {d.room.name: d.sp_heads for d in engine.run_building(BuildingConditions(**k9_, drawing_mode=m_, force={"SP": True})).floors[0].designs} for m_ in ("law", "practice")}
assert sp9_["law"]["青果冷蔵庫"] > 0 and sp9_["practice"]["青果冷蔵庫"] == 0, sp9_
# 法令順守版は、散水が届かない所にヘッドを足し、図面に描かれた補助散水栓を残す（苫小牧錦岡）
from setsubi_draw import design as de_
from setsubi_draw.model import Terminal as Te_
from shapely.geometry import Point as Pt_, box as bx_
from types import SimpleNamespace as Ns_
rm_ = Ns_(id=1, name="売場", poly=bx_(0, 0, 9000, 3000))
tm_ = {"SP": [Te_("SP", 1500, 1500, 1, 1, "SPヘッド", radius=2600)]}
dg_ = [Ns_(room=rm_, sp_heads=1, warnings=[])]
de_._fill_sp_gaps(None, dg_, tm_)
left_ = rm_.poly
for t_ in tm_["SP"]:
    left_ = left_.difference(Pt_(t_.x, t_.y).buffer(t_.radius, 32))
assert left_.area < 0.3e6 and dg_[0].sp_heads == len(tm_["SP"]) > 1 and dg_[0].warnings
au9_ = engine.run_building(BuildingConditions(**{**k9_, "aux_points": [[15000, 15000]]}, drawing_mode="law", force={"SP": True},
                                              local_rules=[{"key": "SP", "required": True, "basis": "試験", "scope_uses": "shop,corridor,workroom,kitchen,rest,office,storage,cold,machine,unknown", "aux_hydrant": True}])).floors[0]
assert any(t_.label == "補助散水栓" and (t_.x, t_.y) == (15000, 15000) for rt_ in au9_.routes["SP"] for t_ in rt_.terminals)
try:
    mo_.check(BuildingConditions(drawing_mode="x"))
    raise AssertionError("drawing_mode の誤りを見逃した")
except ValueError:
    pass
output.write_dxf(m9_["practice"], f"{tempfile.mkdtemp()}/p.dxf", ["D"])
# 給水の引込みは、室内が防火区画で分かれていても屋外の管を1本だけ描く（二重に拾わない）
wa9_ = engine.run_building(BuildingConditions(**{**k9_, "site_points": {**(k9_.get("site_points") or {}), "meter": [15000, -20000]}})).floors[0]
sg9_ = [tuple(map(tuple, sorted((s_[0], s_[1])))) for rt_ in wa9_.routes["CW"] for s_ in rt_.segments if "埋設" in str(s_[2])]
assert sg9_ and len(sg9_) == len(set(sg9_)), sg9_
# 苫小牧錦岡の答え合わせ: 意匠図の型番の能力は過去の機器表の値に、売場の換気扇の印6か所は落としどころ版で2台に、桝の間隔は13m以内に
ac_, df_ = os_.standard_ac([{"room": n_, "x": 0, "y": 0, "kw": 14, "label": "P160", "design_model": True} for n_ in ("青果作業室", "鮮魚作業室", "精肉作業室", "休憩室", "事務室")]
                           + [{"room": "店舗(1)", "x": 0, "y": 0, "kw": 25, "label": "P280", "design_model": True}],
                           {"青果作業室": 57.1, "鮮魚作業室": 51.0, "精肉作業室": 49.5, "休憩室": 54.2, "事務室": 36.5, "店舗(1)": 2549.9})
assert [a_["kw"] for a_ in ac_] == [12.5, 12.5, 10.0, 10.0, 7.1, 25] and len(df_) == 5, ac_
pl_ = Ns_(outline=bx_(0, 0, 100000, 60000), rooms=[Ns_(name="風除室", poly=bx_(40000, 0, 50000, 7000))])
kp_ = mo_.keep_shop_fans([{"x": 0, "y": y_} for y_ in (52000, 47000, 41000, 36000, 30000)] + [{"x": 7000, "y": 60000}], pl_)
assert [(k_["x"], k_["y"]) for k_ in kp_] == [(0, 52000), (0, 47000)], kp_
from setsubi_draw import outdoor as od_
rg_ = od_.Ring(bx_(0, 0, 100000, 60000).exterior)
a_, b_ = rg_.proj((1000, 0)), rg_.proj((51000, 0))
assert len(od_._pits_on(rg_, a_, b_, rg_.fwd(a_, b_)[0], 150, 13.0)) == 3 and len(od_._pits_on(rg_, a_, b_, rg_.fwd(a_, b_)[0], 150)) == 2
# 富田林の答え合わせ: 売場の換気扇を2台にまとめるのは寒冷地と小型店だけ、水源は落としどころ版で12個、倉庫からの外気、空調ドレンの行き先
assert [mo_.merge_shop_fans(*a_) for a_ in ((True, False), (False, True), (False, False))] == [True, True, False]
sp12_ = dict(fire_use="4", owner_standard="trial", hs_sprinkler=True, sp_radius=2.8, total_area=5700, floors_above=1)
assert [mo_.sp_heads(BuildingConditions(**sp12_, drawing_mode=m_)) for m_ in ("law", "practice")] == [11, 12]
assert mo_.sp_heads(BuildingConditions(**{**sp12_, "owner_standard": ""}, drawing_mode="practice")) == 11
assert [os_.ac_kw("鮮魚作業室", a_) for a_ in (53.58, 50.9, 47.1, 41.7, 28.9)] == [12.5, 12.5, 12.5, 10.0, 7.1]
dr_ = lambda to_, txt_="", sep_=False: engine._ac_drain_to(Ns_(ac_drain_to=to_, septic=sep_), Ns_(texts=[], other_texts=[Ns_(text=txt_)]))
assert [dr_(""), dr_("", "空調ドレン接続用"), dr_("", "空調ドレン接続用", True), dr_("sewer"), dr_("rain", "空調ドレン接続用")] == ["rain", "sewer", "rain", "sewer", "rain"]
st10_ = next(r_ for r_ in r7_.plan.rooms if r_.name == "倉庫")
e10_ = r7_.plan.outline.exterior.intersection(st10_.poly.buffer(300)).representative_point()
c10_ = dataclasses.replace(c7_, store_inlets=[[e10_.x, e10_.y, 4120]], ac_drain_to="sewer")
r10_ = engine.run_building(c10_).floors[0]
in10_ = [t_ for rt in r10_.routes["OA"] for t_ in rt.terminals]
assert [t_.load for t_ in in10_ if t_.label == "倉庫の給気口"] == [4120] and {t_.label for t_ in in10_} <= {"倉庫の給気口", "給気口"}, {t_.label for t_ in in10_}
assert any("トラップ桝" in n_ for v_ in r10_.sources.values() for n_ in v_) and not any("雨水桝へ）" in n_ for v_ in r10_.sources.values() for n_ in v_)
# 空調ドレンは、桝の位置が分かっていれば、建物の下を横切らずに桝のそばの外壁から出す
pl11_ = Ns_(outline=bx_(0, 0, 100000, 60000), rooms=[], texts=[], fire_lines=[])
dr11_ = engine._ac_drain_outlets(Ns_(ac_drain_to="sewer", sewer_pits=[{"no": 1, "xy": [20000, 61500]}]), pl11_, [Ns_(x=95000, y=30000)])
assert [tuple(round(v_) for v_ in p_) for p_, _ in dr11_] == [(20000, 60000)], dr11_
# 法令順守版は、倉庫から入る分を売場の外気に数えず、売場の換気扇を足して指標に届かせる
l10_ = engine.run_building(dataclasses.replace(c10_, drawing_mode="law")).floors[0]
assert l10_.shop_oa_m3h >= sum(d.vent_req_m3h for d in l10_.designs if d.room.use == "shop") - 1
try:
    engine.run_building(dataclasses.replace(c7_, store_inlets=[[-90000, -90000, 4120]]))
    raise AssertionError("倉庫の外壁にない給気口を受け入れた")
except ValueError:
    pass
# 日向日知屋の図: 掃除用流しが客用トイレの隣の掃除用具庫に描かれていれば、男子の室内に足さない
F12_ = FloorInfo(name="1F", level=1, path="samples/sample_office.dxf",
                 room_polys=[{"name": "売場", "poly": [[0, 0], [60000, 0], [60000, 60000], [0, 60000]]},
                             {"name": "客用トイレ(男)", "poly": [[60000, 0], [64000, 0], [64000, 5000], [60000, 5000]]},
                             {"name": "掃除用具庫1", "poly": [[64000, 0], [66000, 0], [66000, 5000], [64000, 5000]]}])
for mop_ in (False, True):
    F12_.fixture_points = [[61000, 1000, "wc_tank"]] + ([[65000, 2000, "mop"]] if mop_ else [])
    g12_ = engine.run_building(BuildingConditions(fire_use="4", total_area=4200, owner_standard="trial", floors_above=1, floors=[F12_])).floors[0]
    sk_ = [t.x > 64000 for rt in g12_.routes["CW"] for t in rt.terminals if t.label == "掃除用流し" and t.x > 60000]
    assert sk_ == [mop_], sk_
# 雨水桝は敷地境界の外に出さない（日向日知屋: 建物の角と境界が近い）
from setsubi_draw.outdoor import _inside_site
class _P: site_boundary = [(0, 0), (10000, 0), (10000, 10000), (0, 10000)]
assert _inside_site(_P, (9000, 9000), (10800, 10800))[0] <= 9700
assert _inside_site(_P, (5000, 5000), (6000, 6000)) == (6000, 6000)
# 天理嘉幡: 汚水管は隣地をよける点（sewer_via）を通って公共桝へ、厨房図が未着の店は接続点だけで描く、作図に使わない方の平面図の「製氷機」は数えない
R12_ = Ns_(routes={}, sources={}, warnings=[])
pl12_ = Ns_(outline=bx_(0, 0, 50000, 30000), rooms=[], texts=[], other_texts=[], site={"sewer": (-60000, -20000), "sewer_via": ((-5000, 15000), (-5000, -20000))})
od_.drain(R12_, pl12_, [((0, 15000), 20)], pit_gap=13.0)
con12_ = [(a_, b_) for rt in R12_.routes["D"] for a_, b_, l_ in rt.segments if "接続" in l_]
assert con12_[0][0][1] == con12_[0][1][1] == 15000 and con12_[-1][1] == (-60000, -20000) and any(b_ == (-5000, -20000) for _, b_ in con12_), con12_
assert max(math.dist(a_, b_) for a_, b_ in con12_) <= 13000 and all(a_[0] == b_[0] or a_[1] == b_[1] for a_, b_ in con12_)
ro12_ = next(r_ for r_ in r7_.plan.rooms if r_.use == "workroom")
p12_ = ro12_.poly.representative_point()
r12_ = engine.run_building(dataclasses.replace(c7_, kitchen_sheets=[{"room": ro12_.name, "points": [["CW", 15, p12_.x, p12_.y, "シンク"], ["D", 50, p12_.x, p12_.y - 200, "シンク"]]}])).floors[0]
assert [k_["n"] for k_ in r12_.kitchens] == [{"CW": 1, "HW": 0, "D": 1}], r12_.kitchens
# 意匠図に売場の換気扇の印がない店: 台数は減らさず、計算書に「図面の記載どおり」と書かない
from setsubi_draw import store_air as sa12_
for um_, say_ in ((True, "仮定した"), (False, "印のとおり")):
    d12_ = Ns_(room=Ns_(use="shop", name="店舗(2)", area_m2=4261), exhaust_m3h=14400, exhaust_basis="", warnings=[],
               vent_units=[{"room": "店舗(2)", "x": 0, "y": i_ * 5000, "m3h": 2400, "wall": True, "design_model": True, **({"unmarked": True} if um_ else {})} for i_ in range(6)])
    w12_ = []
    sa12_.trim_shop_exhaust(pl12_, [d12_], w12_)
    assert len(d12_.vent_units) == 6 and say_ in w12_[0] and ("仮定" in d12_.exhaust_basis) == um_, (w12_, d12_.exhaust_basis)
# 長い通路の床排水は1か所に集めず、20m以内ごとに分けて出す
sp12_ = engine._split_long([Ns_(x=0, y=y_) for y_ in (-22300, -20200, -14600, -9000, -7500, -3400, 1600, 6000, 10800, 15800, 17700, 23750)], 20000)
assert len(sp12_) >= 3 and sum(map(len, sp12_)) == 12 and all(max(t_.y for t_ in g_) - min(t_.y for t_ in g_) <= 20000 for g_ in sp12_), [[t_.y for t_ in g_] for g_ in sp12_]
# 喫煙室: 法令順守版は、出入口の気流 0.2m/s に足りる風量まで増やす
for law_, q12_ in ((True, 1160), (False, 800)):
    ds12_, tm12_ = design.design_rooms(Ns_(rooms=[Room(id=0, poly=box(0, 0, 2000, 2000), name="喫煙室", use="rest")]),
                                       design.Options(sprinkler=False, owner="trial", law=law_, vent_units=[{"room": "喫煙室", "x": 0, "y": 0, "m3h": 800, "label": "F"}]))
    assert round(ds12_[0].exhaust_m3h) == q12_ == round(sum(t_.load for t_ in tm12_["EA"])), (law_, ds12_[0].exhaust_m3h)
# 須恵旅石: 冷ケースの床下の横主管の長さ（枝分かれがあっても、最も遠い点まで）、給気・還気ダクトの系統の登録
from setsubi_draw import selfcheck as sc14_, rules as ru14_, symbols as sy14_
from setsubi_draw.model import Route as Rt14_
assert sc14_._case_run(Rt14_("D", (0, 0), [], [((0, 0), (0, 30000), "D 冷ケース"), ((0, 30000), (40000, 30000), "D 冷ケース"), ((0, 30000), (-5000, 30000), "D 冷ケース")])) == 70000
assert {"SA", "RA"} <= set(ru14_.SYSTEMS) and {"SA", "RA"} <= set(sy14_.LINE_STYLE) and {"SA", "RA"} <= set(ru14_.MATERIALS)
# 意匠図に描かれたヘッド: 設備の位置と確かめた図（sp_points_fixed）のときだけ使い、ふつうは参考にとどめる（桂川土居は意匠図 412個・設備図 510個で合わなかった）
sp14_ = BuildingConditions(fire_use="4", total_area=5431, owner_standard="trial", sp_points=[[1500, 1500], [-400, 1500]])
jd14_ = requirements.judge(sp14_, FloorInfo("1F", 1, "", 6.0), 5431, False)
assert design.Options.from_conditions(sp14_, jd14_).sp_points == []
assert design.Options.from_conditions(dataclasses.replace(sp14_, sp_points_fixed=True), jd14_).sp_points == [(1500, 1500), (-400, 1500)]
#   使うとき: 落としどころ版は描かれた所だけ、法令順守版は描かれていない室と届かない所に足す
rs14_ = [Room(id=0, poly=box(0, 0, 9000, 3000), name="休憩室", use="rest"), Room(id=1, poly=box(9000, 0, 12000, 3000), name="事務室", use="office")]
for law_ in (True, False):
    ds14_, tm14_ = design.design_rooms(Ns_(rooms=rs14_), design.Options(owner="trial", law=law_, sp_radius=2.8, sp_points=[(1500, 1500), (-400, 1500)],
                                                                        ventilation=False, air_conditioning=False))
    xy14_ = {(round(t_.x), round(t_.y)) for t_ in tm14_["SP"]}
    assert {(1500, 1500), (-400, 1500)} <= xy14_ and all(t_.radius == 2800 for t_ in tm14_["SP"]), xy14_
    assert (ds14_[0].sp_heads > 2 and ds14_[1].sp_heads >= 1) if law_ else [d_.sp_heads for d_ in ds14_] == [2, 0], (law_, [d_.sp_heads for d_ in ds14_])
# 流水検知装置の数: 区画の面積 → 個数（富田林・天理嘉幡・須恵旅石・下関長府・桂川土居・苫小牧錦岡の答え）
def nz15_(*a_):
    rm_ = [NS_(area_m2=v_, poly=box(i_ * 10, 0, i_ * 10 + 10, 10)) for i_, v_ in enumerate(a_)]
    gs_ = lambda: [[NS_(room_id=i_)] for i_ in range(len(a_))]
    ls_, w_ = mo_.sp_zone_limits(sum(a_), 3000)
    return next(len(p_) for l_ in ls_ + [0] for p_ in [engine._pack_zones(NS_(rooms=rm_), gs_(), l_ or 3000)] if len(p_) <= w_ or not l_)
assert [nz15_(*a_) for a_ in ((1708.71, 1436.72, 2647.35), (1567, 1337, 2694), (2514, 1252, 2618), (1585, 1078, 1350), (2522, 2996), (1900, 2100, 1745))] == [2, 2, 3, 2, 2, 2]
# 天理嘉幡の答え合わせ: 温暖地の大きい店の換気・空調の値（答えの機器表と同じになるか）
assert [mo_.warm_shop_air(a_) for a_ in (4261.2, 4208.8, 5992.8, 1487.0)] == [2850, 2810, None, None]
# 下関長府の答え合わせ: 排気扇の式は売場2,912m2（1,950×6）と桂川土居（2,730×6）でも合う。売場の25kWの組数、流水検知装置の数
assert [mo_.warm_shop_air(a_) for a_ in (2912.17, 4085.475)] == [1950, 2730]
assert mo_.warm_shop_air(2448.227) == 1640      # 敷戸（延べ3,000m2以上で売場2,500m2未満）
from shapely.geometry import box as bx15_
sh15_ = lambda a_: [Ns_(name="店舗(1)", area_m2=a_, poly=bx15_(0, 0, 50000, 50000))]
un15_ = lambda n_, x_=51000: [{"room": "店舗(1)", "x": x_, "y": 1200 * i_, "kw": 25, "design_model": True} for i_ in range(n_)]
for a_, n_ in ((2912.17, 12), (3808.2, 16), (4085.475, 17), (4208.8, 18), (4261.2, 18)):
    assert os_.shop_ac_count(un15_(n_), sh15_(a_), True, True)[1] == "", (a_, n_)
u15_, w15_ = os_.shop_ac_count(un15_(13) + un15_(3, -30000), sh15_(2912.17), True, True)
assert len(u15_) == 12 and all(a_["x"] > 0 for a_ in u15_) and "12 組" in w15_
assert len(os_.shop_ac_count(un15_(16), sh15_(2912.17), False, True)[0]) == 16 and len(os_.shop_ac_count(un15_(9), sh15_(4923), True, True, True)[0]) == 9          # 須恵旅石はデシカント空調の併用なので足さない
assert os_.shop_ac_count(un15_(17), sh15_(3775), True, False) == (un15_(17), "")          # 寒冷地は触らない
assert [os_.ac_kw(n_, a_, warm=True) for n_, a_ in (("精肉作業室", 51.45), ("惣菜作業室", 56.38), ("事務室", 34.8), ("事務室", 24.7), ("鮮魚作業室", 50.95), ("精肉作業室", 66.4), ("テナント事務室", 7.8))] \
    == [12.5, 14.0, 7.1, 7.1, 12.5, 14.0, 3.6]
assert os_.ac_kw("惣菜作業室", 56.38) == 14.0 and math.ceil(os_.SEPTIC_N_HIGH * 5430.58) >= 565 and os_.work_ceiling_ea(True) == 2080 and os_.work_ceiling_ea(False) == 1920
assert os_.ach_m3h("客用トイレ(女)", 17.1, 2.5, warm=True) == (430, 10)
warm_ = BuildingConditions(fire_use="4", total_area=5598, owner_standard="trial")
assert os_.is_warm_large(warm_) and not os_.is_warm_large(dataclasses.replace(warm_, cold_region=True)) and not os_.is_warm_large(dataclasses.replace(warm_, total_area=2000))
# 意匠図に換気扇の印がない温暖地の大きい店: 排気扇6台・売場の給気口5か所・倉庫の給気口4か所を、過去の2店と同じ並びで置く
rm13_ = [Room(id=0, poly=box(-18000, -21000, 11000, 30000), name="店舗(1)", use="shop"), Room(id=1, poly=box(11000, -29000, 56000, 30000), name="店舗(2)", use="shop"),
         Room(id=2, poly=box(-3000, -29000, 11000, -21000), name="風除室", use="corridor"), Room(id=3, poly=box(-30000, -29000, -18000, 8000), name="惣菜作業室", use="workroom"),
         Room(id=4, poly=box(-45000, 8000, -18000, 30000), name="倉庫", use="storage")]
from shapely.ops import unary_union as uu_
pl13_ = Ns_(rooms=rm13_, outline=uu_([r_.poly.buffer(1) for r_ in rm13_]))
op13_ = design.Options(sprinkler=False, owner="trial", warm=True)
c13_ = dataclasses.replace(warm_, elec_points=[[-43000, 33000, "発電機"]])
no13_ = sa12_.warm_layout(pl13_, c13_, op13_, "practice")
f13_ = [(v_["x"], v_["y"]) for v_ in op13_.vent_units]
assert len(f13_) == 6 and sum(abs(x_ - 56000) < 5 for x_, _ in f13_) == 4 and sum(abs(y_ - 30000) < 5 for _, y_ in f13_) == 2 and op13_.store_inlets and no13_, f13_
assert len(pl13_.warm_inlets) == 5 and min(math.dist(a_, b_) for a_ in pl13_.warm_inlets for b_ in f13_) >= 3000
st13_ = sa12_.store_inlet_list(pl13_, [Ns_(room=rm13_[3], exhaust_m3h=10040), Ns_(room=rm13_[0], exhaust_m3h=17100)], c13_)
assert [q_ for *_, q_ in st13_] == [4070] * 4 and all(abs(y_ - 30000) < 5 and math.dist((x_, y_), (-43000, 33000)) >= 3000 for x_, y_, _ in st13_), st13_
#   倉庫の給気口は、冷凍機の置場の前でも動かさない（桂川土居の答えと同じ。知らせるだけ）
assert sa12_._store_spots(pl13_, dataclasses.replace(c13_, shop_inlet_avoid=[[-45000, 29500, -32000, 36000]])) == sa12_._store_spots(pl13_, c13_)
#   キュービクルと屋外の受水槽の前は、壁に余裕があれば避ける。余裕がなければ今までの位置（橿原豊田）
q16_ = dataclasses.replace(c13_, elec_points=[[-43000, 33000, "キュービクル"]])
s16_ = sa12_._store_spots(pl13_, q16_)
assert all(math.dist(p_, (-43000, 33000)) >= 4000 for p_ in s16_) and sa12_._store_spots(pl13_, dataclasses.replace(c13_, elec_points=[])) != s16_, s16_
t16_ = Ns_(rooms=rm13_, outline=pl13_.outline, texts=[Ns_(text="受水槽", x=-43000, y=33000)], other_texts=[])
assert sa12_._store_spots(t16_, dataclasses.replace(c13_, elec_points=[])) == s16_
assert sa12_._store_spots(pl13_, dataclasses.replace(c13_, elec_points=[[x_, 33000, "キュービクル"] for x_ in range(-45000, -15000, 5000)])) == sa12_._store_spots(pl13_, dataclasses.replace(c13_, elec_points=[]))
#   近畿の大きい店の空調（富田林・天理嘉幡・御所・橿原豊田）。ほかの地域と、所在地を入れない店は変えない
assert os_.is_kinki(dataclasses.replace(warm_, prefecture="奈良県")) and not os_.is_kinki(dataclasses.replace(warm_, prefecture="宮崎県")) and not os_.is_kinki(warm_)
assert [os_.ac_kw(n_, 35, warm=True, kinki=True) for n_ in ("事務室", "惣菜作業室")] == [14.0, 12.5] and [os_.ac_kw(n_, 35, warm=True) for n_ in ("事務室", "惣菜作業室")] == [7.1, 14.0]
assert os_.ac_kw("テナント事務室", 8, warm=True, kinki=True) == os_.ac_kw("テナント事務室", 8, warm=True)
#   側溝の下をくぐる管の離れと、屋外の受水槽の水抜き
from setsubi_draw import outdoor as od16_
assert abs(od16_._crossing_gap([(0, 0), (0, -20000)], {"line": [(-5000, -10000), (5000, -10000)], "bottom": 1.45}, 1.6, 0.01, 150) - 0.1) < 1e-6
assert od16_._crossing_gap([(0, 0), (0, -5000)], {"line": [(-5000, -10000), (5000, -10000)], "bottom": 1.45}, 1.6, 0.01, 150) is None
for d_, want_ in ((1.6, True), (3.5, False)):
    pl16_ = Ns_(outline=box(0, 0, 40000, 30000), texts=[], other_texts=[], site={"sewer": (20000, -20000)}, single_relay=True, sewer_crossings=[{"name": "側溝", "line": [[0, -10000], [40000, -10000]], "bottom": 1.45}])
    R16_ = Ns_(routes={}, warnings=[], sources={})
    od16_.drain(R16_, pl16_, [((0, 15000), 10), ((20000, 0), 10)], sewer_depth=d_, perim_min=150, extra=[((-5000, 28000), 2.0, od16_.TANK_DRAIN)])
    assert any("余裕は約" in w_ for w_ in R16_.warnings) is want_, (d_, R16_.warnings)
    assert any("受水槽の水抜き" in v_ and "トラップ付き桝" in v_ for vs_ in R16_.sources.values() for v_ in vs_)
    if want_:
        assert any("側溝の下をくぐり" in w_ for w_ in R16_.warnings)
#   給気口の並びの下に屋外機があっても、別の壁へ移さずに知らせる（答えも地上の屋外機の上に並ぶ）
ds13_ = [Ns_(room=r_, exhaust_m3h=0, vent_req_m3h=0, warnings=[], exhaust_basis="", vent_units=[]) for r_ in rm13_]
ds13_[1].vent_units = [v_ for v_ in op13_.vent_units]
ds13_[1].exhaust_m3h = sum(v_["m3h"] for v_ in op13_.vent_units)
R13_ = Ns_(routes={}, warnings=[], sources={(round(pl13_.warm_inlets[2][0]) + 900, round(pl13_.warm_inlets[2][1])): ["屋外機"]})
sa12_.place(R13_, pl13_, ds13_, practice=True, store_inlets=st13_, warm=True, cond=c13_)
in13_ = [rt_.source for rt_ in R13_.routes["OA"] if rt_.terminals[0].label == "給気口"]
assert len(in13_) == 5 and all(abs(x_ - 56000) < 5 for x_, _ in in13_) and any("屋外機のすぐ上" in w_ for w_ in R13_.warnings), in13_
#   日向日知屋: 意匠図の印が5台（端の壁3・横の壁2）のとき6台にし、給気口は端の壁の空いた所へずらす。印が2台の店・法令順守版は足さない
mk15_ = [(56000, 26200), (56000, 19400), (56000, 11900), (51200, 30000), (45000, 30000)]
fan15_ = lambda n_: [{"room": "店舗(2)", "x": x_, "y": y_, "m3h": 2400, "wall": True, "design_model": True} for x_, y_ in mk15_[:n_]]
shut15_ = [54000, -10000, 57000, 9000]
for n_, md_, want_ in ((5, "practice", 6), (2, "practice", 2), (5, "law", 5)):
    o15_ = design.Options(sprinkler=False, owner="trial", warm=True, vent_units=fan15_(n_))
    sa12_.warm_layout(pl13_, dataclasses.replace(c13_, shop_inlet_avoid=[shut15_]), o15_, md_)
    assert len(o15_.vent_units) == want_, (n_, md_, len(o15_.vent_units))
    if want_ == 6:
        v15_ = o15_.vent_units[-1]
        assert abs(v15_["x"] - 56000) < 5 and v15_["y"] < 11900 - 5000 and v15_["added"] and v15_["m3h"] == mo_.warm_shop_air(sum(r_.area_m2 for r_ in rm13_[:2])), v15_
    if md_ == "practice":
        in15_ = pl13_.warm_inlets
        assert len(in15_) == 5 and all(abs(x_ - 56000) < 5 and y_ < -10000 for x_, y_ in in15_), in15_
sa12_.warm_layout(pl13_, c13_, op13_, "practice")
#   冷ケースの床下の主管は、孔の指定がない店も屋外の桝まで描く
from setsubi_draw import case_drain as cd15_
R15_ = Ns_(routes={}, warnings=[], sources={})
o15_ = cd15_.route(R15_, Ns_(outline=box(0, 0, 60000, 40000), site={"sewer": (70000, -5000)}), [(40000, 5000 + 4000 * i_) for i_ in range(4)], main_min=100)
assert len(o15_) == 1 and any("トラップ付き" in v_ for vs_ in R15_.sources.values() for v_ in vs_) and all("100A" in s_[2] for s_ in R15_.routes["D"][0].segments), o15_
#   ピット掘込図のない店は、仮定した排水点を直接渡せる。建物の外の点は入力の誤りとして止める（都農）
pl15_ = Ns_(outline=box(0, 0, 60000, 40000))
assert cd15_.read({"points": [[40000, 5000], [40000, 9000]]}, pl15_) == [(40000.0, 5000.0), (40000.0, 9000.0)]
try:
    cd15_.read({"points": [[40000, 5000], [70000, 9000]]}, pl15_)
    raise AssertionError("建物の外の排水点を通した")
except ValueError as ex_:
    assert "70000" in str(ex_)
#   梁下通しの範囲の指定: 範囲の中の出口だけを深くする
R15_ = Ns_(routes={}, warnings=[], sources={})
c15_ = dataclasses.replace(warm_, drain_under_beam=1.0, drain_under_beam_boxes=[[59000, 0, 61000, 20000]])
assert engine._under_beam(R15_, c15_, [((60000, 10000), 10), ((30000, 0), 10)]) > 1.0 and len(R15_.under_beam["need"]) == 1
assert engine._under_beam(Ns_(routes={}, warnings=[], sources={}), c15_, [((30000, 0), 10)]) == 0
#   高感度型のヘッドは、もう一方の有効散水半径での個数も出す
r15_ = Ns_(rooms=[Room(id=0, poly=box(0, 0, 30000, 30000), name="店舗", use="shop")], grid_lines=([7500.0 * i_ for i_ in range(5)],) * 2)
n15_ = {r_: sum(d_.sp_heads for d_ in design.design_rooms(r15_, design.Options(owner="trial", sp_radius=r_, ventilation=False, air_conditioning=False))[0]) for r_ in (2.6, 2.8)}
assert engine._sp_other_radius(r15_, design.Options(owner="trial", sp_radius=2.6, ventilation=False, air_conditioning=False)) == (2.8, n15_[2.8]) and n15_[2.8] < n15_[2.6], n15_
assert engine._sp_other_radius(r15_, design.Options(owner="trial", sp_radius=2.3)) is None
#   配置図に給気口と天井内の換気扇の印がある店は、その位置に置く（関片倉 A-10）。数が違えば知らせて自動の位置に戻す
mk13_ = [[56000, -25000 + 3500 * i_] for i_ in range(5)]
for in_, ok_ in ((mk13_, True), (mk13_[:4], False)):
    cm13_ = dataclasses.replace(c13_, shop_inlets=in_, work_ceiling_fans=[[-29500, 0], [-29500, 6000]])
    om13_ = design.Options(sprinkler=False, owner="trial", warm=True)
    sa12_.warm_layout(pl13_, cm13_, om13_, "practice")
    Rm13_ = Ns_(routes={}, warnings=[], sources={})
    sa12_.place(Rm13_, pl13_, ds13_, practice=True, store_inlets=st13_, warm=True, cond=cm13_)
    ys13_ = sorted(rt_.source[1] for rt_ in Rm13_.routes["OA"] if rt_.terminals[0].label == "給気口")
    assert len(ys13_) == 5 and (max(abs(a_ - b_[1]) for a_, b_ in zip(ys13_, mk13_)) < 5) is ok_, ys13_
    assert any("印は 4 か所" in w_ for w_ in Rm13_.warnings) is not ok_
    assert sum("天井内 有圧換気扇" in v_ for vs_ in Rm13_.sources.values() for v_ in vs_) == 2
#   施工区分表が A/B/C で書かれた店は、その区分を既定より優先する（関片倉 A-02）
from setsubi_draw import koji_kubun as kk13_
B13_ = Ns_(cond=Ns_(kubun=[["C", "公設", "区分表"]], septic=False), floors=[Ns_(plan=Ns_(site={"sewer": (0, 0), "meter": (0, 0)}), routes={}, penetrations=[], warnings=[])])
assert [k_ for _, k_, _ in kk13_.items(B13_)] == ["C", "A"]
#   付けないと決めた店（[]）、法令順守版、寒冷地には付けない
for cc_, md_, wm_ in ((dataclasses.replace(c13_, store_inlets=[]), "practice", True), (c13_, "law", True), (c13_, "practice", False)):
    oo_ = design.Options(sprinkler=False, owner="trial", warm=wm_)
    sa12_.warm_layout(pl13_, cc_, oo_, md_)
    assert not oo_.store_inlets and sa12_.store_inlet_list(pl13_, [], dataclasses.replace(cc_, store_inlets=[])) == [], (md_, wm_)
# 須恵旅石: 外気を取り入れるデシカント空調がある店（売場の換気扇の印が1台）は、売場の給気口1か所だけ。倉庫の給気口・天井内の換気扇・送風機は置かない
def des_(texts, fans, **k):
    pl = Ns_(rooms=rm13_, outline=pl13_.outline, texts=[Ns_(text=t_, x=0, y=0) for t_ in texts], other_texts=[])
    op = design.Options(sprinkler=False, owner="trial", warm=True)
    op.vent_units = [{"room": "店舗(2)", "x": 40000 + 6000 * i_, "y": 30000, "m3h": 3700, "wall": True, "design_model": True, "label": "有圧換気扇"} for i_ in range(fans)]
    return pl, op, sa12_.warm_layout(pl, dataclasses.replace(c13_, **k), op, k.get("drawing_mode") or "practice")
pl15_, op15_, no15_ = des_(["ﾃﾞｼｶﾝﾄ空調機"], 1)
assert pl15_.desiccant and not op15_.store_inlets and not op15_.store_transfer and no15_
assert [des_(t_, n_, **k_)[0].desiccant for t_, n_, k_ in ((["デシカント"], 5, {}), (["冷凍機"], 1, {}), (["デシカント"], 1, {"desiccant": False}), ([], 1, {"desiccant": True}),
                                                          (["デシカント"], 1, {"drawing_mode": "law"}))] == [False, False, False, True, False]
ds15_ = [Ns_(room=r_, exhaust_m3h=0, vent_req_m3h=0, warnings=[], exhaust_basis="", vent_units=[]) for r_ in rm13_]
ds15_[1].vent_units, ds15_[1].exhaust_m3h, ds15_[3].exhaust_m3h = op15_.vent_units, 3700, 2000
w15_ = []
sa12_.trim_shop_exhaust(pl15_, ds15_, w15_)
q15_ = mo_.shop_fan_m3h(sum(r_.area_m2 for r_ in rm13_[:2]))
assert ds15_[1].exhaust_m3h == q15_ < 3700 and w15_
R15_ = Ns_(routes={}, warnings=[], sources={})
sa12_.place(R15_, pl15_, ds15_, practice=True, store_inlets=[], warm=True, cond=c13_)
assert [rt_.terminals[0].load for rt_ in R15_.routes["OA"]] == [q15_] and not any("天井内 有圧換気扇" in n_ for v_ in R15_.sources.values() for n_ in v_)
assert R15_.desiccant_need == 2000, R15_.desiccant_need
#   図面に給気口の印があれば、1か所でもその位置に置く
pl15_.warm_inlets, R15b_ = [(56000, -20000)], Ns_(routes={}, warnings=[], sources={})
sa12_.place(R15b_, pl15_, ds15_, practice=True, store_inlets=[], warm=True, cond=dataclasses.replace(c13_, shop_inlets=[[56000, -20000]]))
assert [round(v_) for v_ in R15b_.routes["OA"][0].source] == [56001, -20000], R15b_.routes["OA"][0].source
# 須恵旅石: 冷ケースの横主管が長く、基礎梁の孔では落差が足りない系統だけを梁の下に通し、屋外の管の深さにも入れる
from setsubi_draw import rules as ru16_, selfcheck as sc16_
from setsubi_draw.model import Route as Rt16_
c16_ = lambda **k_: BuildingConditions(fire_use="4", beam_sleeves=[[0, 0], [0, 9000]], drain_start_depth=0.42, **k_)
R16_ = lambda: Ns_(routes={"D": [Rt16_("D", (0, 0), [], [((0, 0), (86000, 0), "D 冷ケース 100A 1/100 床下")]), Rt16_("D", (0, 9000), [], [((0, 9000), (20000, 9000), "D 冷ケース 100A 1/100 床下")])]},
                  sources={}, warnings=[])
assert [(a_, round(m_), round(v_, 2)) for a_, m_, v_ in sc16_.case_under_beam(R16_(), c16_())] == [((0, 0), 86, 0.97)]
r16_ = R16_()
assert engine._case_under_beam(r16_, c16_(drain_under_beam=1.0)) == [((0, 0), 1.0 + 0.10 + 0.114)] and any("梁下通し 100A" in n_ for v_ in r16_.sources.values() for n_ in v_)
assert "drain_under_beam にない" in (engine._case_under_beam(r16_, c16_()) and r16_.warnings[-1])
def dr16_(**k_):
    r_ = Ns_(routes={}, sources={}, warnings=[])
    od_.drain(r_, Ns_(outline=box(0, 0, 100000, 60000), texts=[], other_texts=[], site={"sewer": [104000, 30000]}), [((0, 30000), 20), ((100000, 10000), 20)], **k_)
    return float(re.search(r"最終桝の管底は GL-([0-9.]+)m", " ".join(r_.warnings)).group(1))
assert abs(dr16_(deep=[((0, 30000), ru16_.PIT_START_DEPTH + 1.0)]) - dr16_() - 1.0) < 0.02 and dr16_(deep=[((100000, 10000), ru16_.PIT_START_DEPTH + 0.05)]) == dr16_()
#   中継ポンプ槽に集める店でも、槽へ入る管の深さに入れる
def rl16_(**k_):
    r_ = Ns_(routes={}, sources={}, warnings=[])
    od_.drain(r_, Ns_(outline=box(0, 0, 100000, 60000), texts=[], other_texts=[], site={"sewer": [104000, 30000], "sewer_relay": [100000, 0]}), [((0, 30000), 20), ((100000, 10000), 20)], **k_)
    return float(re.search(r"流入の管底は GL-([0-9.]+)m", " ".join(r_.warnings)).group(1))
assert abs(rl16_(deep=[((0, 30000), ru16_.PIT_START_DEPTH + 1.0)]) - rl16_() - 1.0) < 0.02
# 日南平野: 外周の管から離れて描かれた中継ポンプ槽は、外周から自然流下の管でつなぎ、槽から公共桝へ圧送する（外周の管の上に寄せない）
r17_ = Ns_(routes={}, sources={}, warnings=[])
od_.drain(r17_, Ns_(outline=box(0, 0, 100000, 60000), texts=[], other_texts=[], site={"sewer": [-5000, 65000], "sewer_relay": [115000, 30000], "sewer_via": [[115000, 65000]]}, single_relay=True),
          [((0, 30000), 20), ((100000, 10000), 20)])
sg17_ = [s_ for v_ in r17_.routes["D"] for s_ in v_.segments]
pu17_ = [k_ for k_, v_ in r17_.sources.items() if any("中継ポンプ槽" in n_ for n_ in v_)]
assert pu17_ == [(115000, 30000)], pu17_
assert any(b_ == (115000, 30000) and "圧送" not in l_ for _, b_, l_ in sg17_)                  # 槽へは自然流下
assert [(a_, b_) for a_, b_, l_ in sg17_ if "圧送" in l_] == [((115000, 30000), (115000, 65000)), ((115000, 65000), (-1000, 65000))], sg17_      # 公共桝の4m手前の桝で受ける
# 東水巻: 隣の区画との界壁には、排水の出口も竪樋も置かない。図面の竪樋は少なくても位置を残す
from shapely.geometry import LineString as LS14_
from setsubi_draw import outdoor as od14_
pl14_ = Ns_(outline=box(0, 0, 60000, 40000), rooms=[], fire_lines=[], texts=[], party_walls=[LS14_([(0, 0), (0, 40000)]), LS14_([(0, 40000), (40000, 40000)])])
assert engine._outfall(pl14_, [Ns_(x=1000, y=20000)])[1] == 0, engine._outfall(pl14_, [Ns_(x=1000, y=20000)])
assert engine._outfall(pl14_, [Ns_(x=50000, y=39000)])[1] == 40000
R14_ = Ns_(warnings=[], sources={}, routes={})
od14_.rain(R14_, pl14_, downspouts=[(50000, 40000)], roof_area=2400, ditch=True)
ds14_ = [k for k, v in R14_.sources.items() if "竪樋" in v]
assert (50000, 40000) in ds14_ and len(ds14_) >= 4 and not any(y_ > 39000 and x_ < 40000 for x_, y_ in ds14_), ds14_
del pl14_.party_walls
assert engine._outfall(pl14_, [Ns_(x=1000, y=20000)]) == (0, 20000)
#   L字形の室でも、ヘッドは室の中だけに置く
rm14_ = Room(id=0, poly=box(0, 0, 9000, 30000).union(box(0, 0, 21000, 9500)), name="倉庫", use="storage")
assert all(rm14_.poly.contains(Point(p_)) for p_ in design._sprinkler_points(rm14_, 2600))
try:
    BuildingConditions(grid_lines={"x": [0, 1]})
    raise SystemExit("grid_lines の検査が効いていない")
except ValueError:
    pass
# 関片倉の答え合わせ: 便房160、補助散水栓は売場以外の全体を包む、パスは通路を先に選び休憩室に喫煙室の分を足す
rs15_ = [Room(id=0, poly=box(0, 0, 40000, 60000), name="店舗(1)", use="shop"), Room(id=1, poly=box(-4000, 0, 0, 40000), name="通路", use="corridor"),
         Room(id=2, poly=box(-14000, 0, -4000, 20000), name="惣菜作業室", use="workroom"), Room(id=3, poly=box(-14000, 20000, -4000, 45000), name="精肉冷蔵庫", use="storage"),
         Room(id=4, poly=box(-30000, 45000, 0, 60000), name="倉庫", use="storage"), Room(id=5, poly=box(0, -3000, 2500, -504), name="福祉型便房", use="toilet"),
         Room(id=6, poly=box(-14000, -8000, -4000, 0), name="段ボール置場", use="storage"), Room(id=7, poly=box(-4000, -6000, 0, 0), name="休憩室", use="rest"),
         Room(id=8, poly=box(-4000, -8000, 0, -6000), name="喫煙室", use="rest")]
pl15_ = Plan(rooms=rs15_, walls=[], texts=[], fixtures=[], outline=uu_([r_.poly for r_ in rs15_]))
kw15_ = dict(sprinkler=True, sp_aux=True, owner="trial", store_inlets=True, hydrant=False, smoke=False, air_conditioning=False)
n15_ = {}
for wm_, pts_ in ((True, []), (False, []), (True, [[-3700, 2000]]), (True, [[-3700, 2000], [-3700, 30000], [-15000, 45300]])):
    ds15_, tm15_ = design.design_rooms(pl15_, design.Options(warm=wm_, aux_points=pts_, **kw15_))
    n15_[wm_, len(pts_)] = [t_ for t_ in tm15_["SP"] if t_.label == "補助散水栓"]
ax15_ = n15_[True, 0]
back15_ = uu_([r_.poly for r_ in rs15_ if r_.use != "shop"])
assert back15_.difference(uu_([Point(t_.x, t_.y).buffer(15000, 64) for t_ in ax15_])).area < 1e7 and all(rs15_[t_.room_id].name not in ("精肉冷蔵庫", "福祉型便房") for t_ in ax15_)
assert len(ax15_) > len(n15_[False, 0]) and len(n15_[True, 1]) > 1 and len(n15_[True, 3]) == 3, {k: len(v) for k, v in n15_.items()}
ds15_, _ = design.design_rooms(pl15_, design.Options(warm=True, **kw15_))
assert ds15_[5].exhaust_m3h == 160 and ds15_[8].exhaust_m3h == 800, (ds15_[5].exhaust_m3h, ds15_[8].exhaust_m3h)
q15_ = ds15_[7].pass_m3h
R15_ = Ns_(routes={}, warnings=[], sources={})
sa12_.place(R15_, pl15_, ds15_, store_inlets=[[-20000, 60000, 4000]], warm=True, cond=c13_)
ps15_ = [n_ for v_ in R15_.sources.values() for n_ in v_ if n_.startswith("パス")]
assert any(f" {q15_ + 800:.0f}m3/h" in n_ for n_ in ps15_) and all("段ボール" not in n_ for n_ in ps15_), ps15_
#   汚水の中継ポンプ槽: 公共桝が浅くて届かない TRIAL の店は、1台に集めて圧送する。深さが十分なら自然流下のまま
for dep_, rel_, trial_, want_ in ((0.9, None, True, 1), (0.9, None, False, 0), (3.5, None, True, 0), (0.0, (-10000, 20000), True, 1)):
    pl15_.site = dict({"sewer": (45000, -12000)}, **({"sewer_relay": rel_} if rel_ else {}))
    pl15_.single_relay = trial_
    R15_ = Ns_(warnings=[], sources={}, routes={})
    od14_.drain(R15_, pl15_, [((-14000, 10000), 60), ((-30000, 50000), 40), ((20000, 60000), 30)], sewer_depth=dep_ or None, start_depth=0.5)
    pu15_ = [k for k, v in R15_.sources.items() if any("中継ポンプ槽（屋外" in n_ for n_ in v)]
    assert len(pu15_) == want_, (dep_, rel_, trial_, pu15_)
    if want_:
        sg15_ = [s_ for rt_ in R15_.routes["D"] for s_ in rt_.segments]
        assert any("圧送" in s_[2] and math.dist(s_[1], (45000, -12000)) < 4001 for s_ in sg15_) and sum("接続" in s_[2] for s_ in sg15_) == 1 and not hasattr(R15_, "sewer_arrival")
# 東水巻の答え合わせ: 阻集器は冷蔵庫・冷凍庫の境目の壁の前、フードは1台に1本のダクト、界壁のある区画は横の外壁へ排気し売場の屋外機は屋上、空調機の番号の欠番、通り芯と柱のずれ
from setsubi_draw import sizing as sz15_, store_air as sa15_, io_input as io15_
rm15_ = lambda i_, n_, u_, *b_: Room(id=i_, poly=box(*b_), name=n_, use=u_)
gt15_ = engine._gt_by_cold(Ns_(rooms=[rm15_(0, "精肉作業室", "workroom", 0, 0, 6000, 7000), rm15_(1, "精肉冷凍庫", "cold", 6000, 0, 10000, 3000), rm15_(2, "精肉冷蔵庫", "cold", 6000, 3000, 10000, 7000),
                                      rm15_(3, "惣菜冷蔵庫", "cold", -4000, 0, 0, 7000)]), [rm15_(0, "精肉作業室", "workroom", 0, 0, 6000, 7000)])
assert abs(gt15_[0] - 5550) < 5 and abs(gt15_[1] - 3000) < 400, gt15_
assert engine._gt_by_cold(Ns_(rooms=[rm15_(0, "精肉作業室", "workroom", 0, 0, 6000, 7000)]), [rm15_(0, "精肉作業室", "workroom", 0, 0, 6000, 7000)]) is None
assert [sz15_.hood_duct_size(q_) for q_ in (1370, 1490, 1090, 1710, 390)] == ["φ250", "φ250", "φ250", "φ300", "φ200"]
v15_ = sa15_.split_hoods([{"room": "惣菜作業室", "x": 5000, "y": 0, "m3h": 0, "label": "フード スチコン・焼物器", "at": [[1000, 1000], [2000, 1000]], "hood": [[1150, 1200], [900, 1120]]},
                          {"room": "惣菜作業室", "x": 5600, "y": 0, "m3h": 0, "label": "フード フライヤー", "at": [3000, 1000], "hood": [2100, 750]}], box(0, 0, 20000, 20000).exterior)
assert [v_["label"] for v_ in v15_] == ["フード スチコン", "フード 焼物器", "フード フライヤー"] and [sa15_.unit_m3h(v_) for v_ in v15_] == [1500, 1090, 1710]
assert min(math.dist((a_["x"], a_["y"]), (b_["x"], b_["y"])) for a_ in v15_ for b_ in v15_ if a_ is not b_) > 549
n15_ = [f"{k_:03d}" for k_ in range(1, 24)]
assert engine._unit_number_gap([k_ for k_ in n15_ if k_ != "021"] + ["900", "500"]) == ["021"] and engine._unit_number_gap(n15_) == [] and engine._unit_number_gap(["001", "009"]) == []
assert [os_.ac_kind(n_) for n_ in ("寿司作業室", "惣菜作業室", "鮮魚作業室")] == ["壁掛", "スポット", ""]
cm15_ = Ns_(column_marks=([0, 9000, 18000, 27000], [0, 9000, 18000]))
assert io15_.column_shift(cm15_, {"x": [-255, 8745, 17745, 26745], "y": [0, 9000, 18000]}) == {"x": -255} and io15_.column_shift(Ns_(), {"x": [0, 1, 2], "y": [0, 1, 2]}) == {}
F15_ = FloorInfo(name="1F", level=1, path="samples/sample_office.dxf",
                 room_polys=[{"name": "売場", "poly": [[0, 0], [40000, 0], [40000, 30000], [0, 30000]]},
                             {"name": "風除室", "poly": [[20000, -6000], [30000, -6000], [30000, 0], [20000, 0]]},
                             {"name": "客用トイレ(男)", "poly": [[30000, -6000], [36000, -6000], [36000, 0], [30000, 0]]},
                             {"name": "事務室", "poly": [[36000, -6000], [60000, -6000], [60000, 0], [36000, 0]]},
                             {"name": "精肉作業室", "poly": [[40000, 0], [60000, 0], [60000, 30000], [40000, 30000]]}])
k15_ = dict(fire_use="4", total_area=2000, owner_standard="trial", floors_above=1, floors=[F15_],
            ac_units=[{"room": "売場", "kw": 25, "label": "25kW", "at": [[10000, 10000], [20000, 10000]]}, {"room": "事務室", "kw": 10, "label": "10kW", "at": [[48000, -3000]]}])
p15_ = engine.run_building(BuildingConditions(**k15_, party_walls=[[[0, -500], [0, 30000]], [[0, 30000], [40000, 30000]]])).floors[0]
q15_ = engine.run_building(BuildingConditions(**{**k15_, "total_area": 4000})).floors[0]      # 小型店は、界壁がなくても作業室側の外壁へ出す（今宿・月寒）
front15_ = lambda r_: [rt.source for rt in r_.routes["EA"] if rt.source[1] < -5000 and rt.source[0] < 59000]
assert not front15_(p15_) and front15_(q15_), (front15_(p15_), front15_(q15_))
wc15_ = [rt.source for rt in p15_.routes["EA"]]
assert min(math.dist(a_, b_) for i_, a_ in enumerate(wc15_) for b_ in wc15_[i_ + 1:]) > 500, wc15_
roof15_ = lambda r_: [p_ for p_, v_ in r_.sources.items() if "屋外機（屋上へ）" in v_]
assert len(roof15_(p15_)) == 1 and not roof15_(q15_) and any("屋上の荷重" in w for w in p15_.warnings)
assert sum("屋外機" in v_ for v_ in p15_.sources.values()) == 1 and sum("屋外機" in v_ for v_ in q15_.sources.values()) == 2
# 汚水: 公共桝が浅く自然流下でまったく届かない店（施主標準なし）でも計算が終わり、遠い出口をポンプ槽にまとめる（御所 開発図11）
from types import SimpleNamespace as NS_
from shapely.geometry import box as box_
pl13_ = NS_(outline=box_(0, 0, 60000, 40000), texts=[], site={"sewer": (30000, -80000), "sewer_depth": 1.15}, rooms=[])
R13_ = NS_(routes={}, sources={}, warnings=[])
import signal
if hasattr(signal, "SIGALRM"):
    signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(AssertionError("遠い出口をまとめる繰り返しが終わらない")))
    signal.alarm(20)
od_.drain(R13_, pl13_, [((60000, y_), 20) for y_ in (5000, 15000, 25000, 35000)] + [((5000, 0), 20)])
if hasattr(signal, "SIGALRM"):
    signal.alarm(0)
pu13_ = sum(n.startswith("PU 汚水ポンプ槽") for v in R13_.sources.values() for n in v)
assert 1 <= pu13_ <= 3, pu13_
# 屋外の汚水管の勾配を条件で変えたら、図の文字・注記・法規の確認表が、深さの計算と同じ勾配になる（桜井粟殿 1/150。下水道法施行令8条5号）
from setsubi_draw.selfcheck import ASK as ASK18_, NG as NG18_, OK as OK18_
assert [od_.slope_text(v_) for v_ in (0.01, 1 / 150, 0.017)] == ["1/100", "1/150", "1.7/100"]
for slope18_, mode18_, text18_, mark18_ in ((0, "practice", "1/100", OK18_), (1 / 150, "practice", "1/150", ASK18_), (1 / 150, "law", "1/150", NG18_)):
    r18_ = engine.run_building(BuildingConditions(**k15_, drawing_mode=mode18_, site_points={"sewer": [30000, -20000]}, outdoor_drain_slope=slope18_))
    fl18_ = r18_.floors[0]
    pl18_ = [lab for rt in fl18_.routes["D"] for _, _, lab in rt.segments if "圧送" not in lab]
    assert (text18_ in " ".join(pl18_)) and ("1/150" in " ".join(pl18_)) == bool(slope18_), pl18_
    assert any(f"勾配{text18_} としました" in w for w in fl18_.warnings), fl18_.warnings
    row18_ = next(r_ for r_ in fl18_.laws if r_[0] == "下水道法施行令 8条5号")
    assert text18_ in row18_[2] and row18_[3] == mark18_, row18_
# 滝沢の答え合わせ: 意匠図が2019年までの寒冷地の大きい店は、売場の換気・客用トイレ・売場の空調の組数が温暖地の大きい店の式と合う。日付のない店と2020年からの店は変えない
cold16_ = dataclasses.replace(warm_, total_area=5300, cold_region=True)
early16_ = dataclasses.replace(cold16_, design_date="2019-09-30")
assert [os_.is_cold_early(c_) for c_ in (cold16_, early16_, dataclasses.replace(cold16_, design_date="2020-05-13"), dataclasses.replace(early16_, cold_region=False),
                                         dataclasses.replace(early16_, total_area=2000), dataclasses.replace(early16_, owner_standard=""))] == [False, True, False, False, False, False]
assert os_.ac_kw("青果作業室", 52.9, cold=True) == 12.5 and os_.ac_kw("青果作業室", 52.9) == 10.0 and os_.ac_kw("青果作業室", 28, True, cold=True) == 2.2
# 十和田東の答え合わせ: 意匠図 2019-11-27 の店は、客用トイレと喫煙室は滝沢と同じ、売場の排気扇は2020年からの店と同じ2台
mid16_ = dataclasses.replace(cold16_, design_date="2019-11-27")
assert [(os_.is_cold_early(c_), os_.is_cold_six_fans(c_)) for c_ in (early16_, mid16_, dataclasses.replace(cold16_, design_date="2020-05-13"), cold16_)] == \
    [(True, True), (True, False), (False, False), (False, False)]
for early_, q_ in ((True, 1000), (False, 900)):
    d16_, _ = design.design_rooms(NS(rooms=[Room(id=0, poly=box(0, 0, 2000, 2000), name="喫煙室", use="rest")]),
                                  design.Options(sprinkler=False, owner="trial", cold_large=True, cold_early=early_))
    assert d16_[0].exhaust_m3h == q_, (early_, d16_[0].exhaust_m3h)
def fans16_(**k_):
    r_ = [NS_(id=0, name="店舗(1)", use="shop", area_m2=4074.7, poly=box_(0, 0, 70000, 58000)), NS_(id=1, name="風除室", use="corridor", area_m2=50, poly=box_(30000, -5000, 40000, 0))]
    v_ = [{"room": "店舗(1)", "x": 70000, "y": y_, "m3h": 2160, "wall": True, "design_model": True} for y_ in (30000, 36000, 42000, 48000)] \
        + [{"room": "店舗(1)", "x": x_, "y": 58000, "m3h": 2160, "wall": True, "design_model": True} for x_ in (55000, 64000)]
    d_ = NS_(room=r_[0], vent_units=v_, exhaust_m3h=12960, exhaust_basis="", warnings=["売場は平面図の記載どおり壁付の有圧換気扇 6 台（計 12960 m3/h）で排気します"])
    w_ = []
    store_air.trim_shop_exhaust(NS_(outline=box_(0, 0, 70000, 58000), rooms=r_, desiccant=False), [d_], w_, cold=True, **k_)
    assert not d_.warnings or f"{len(d_.vent_units)} 台（計 {d_.exhaust_m3h:.0f} m3/h）" in d_.warnings[0], d_.warnings
    return [v["m3h"] for v in d_.vent_units], w_
q16_, w16_ = fans16_(early=True, dated=True)
assert q16_ == [2720] * 6 and "滝沢" in w16_[0], (q16_, w16_)
q17_, w17_ = fans16_()
assert len(q17_) == 2 and "design_date" in w17_[0] and "design_date" not in fans16_(dated=True)[1][0]
# 御所: 冷ケースの横主管は、放流先に近くても正面や売場側の外壁へは出さず、倉庫・通路の床下を通して作業室・倉庫側の外壁へ出す
R19_ = lambda n_, u_, *b_: Room(id=hash(n_) % 1000, poly=box(*b_), name=n_, use=u_)
pl19_ = Ns_(outline=box(0, 0, 70000, 60000), site={"sewer": (65000, -40000)}, rooms=[
    R19_("店舗", "shop", 0, 8000, 59000, 60000), R19_("風除室", "corridor", 20000, 0, 40000, 8000), R19_("休憩室", "rest", 40000, 0, 59000, 8000),
    R19_("鮮魚作業室", "workroom", 59000, 0, 70000, 30000), R19_("通路", "corridor", 59000, 30000, 70000, 34000), R19_("精肉作業室", "workroom", 59000, 34000, 70000, 45000),
    R19_("倉庫", "storage", 59000, 45000, 70000, 60000)])
c19_ = Ns_(routes={}, warnings=[], sources={})
o19_ = cd15_.route(c19_, pl19_, [(30000 + 6000 * i_, 27000) for i_ in range(4)] + [(30000 + 6000 * i_, 50000) for i_ in range(4)], main_min=100)
assert sorted(round(w_[0]) for w_, _ in o19_) == [70000, 70000] and all(30000 <= w_[1] <= 34000 or w_[1] >= 45000 for w_, _ in o19_), o19_
assert all(sc14_._case_run(rt_) < 50000 for rt_ in c19_.routes["D"]) and any("作業室・倉庫側の外壁" in w_ for w_ in c19_.warnings)
pl19_.rooms = pl19_.rooms[:1]                     # 裏の室が読めない店は、これまでの決め方のまま
assert len(cd15_.route(Ns_(routes={}, warnings=[], sources={}), pl19_, [(30000, 27000)], main_min=100)) == 1
#   L字の建物では、床下の管を建物の外形の外（トラックヤード）へ出さない（都農）
L19_ = box(0, 0, 60000, 40000).difference(box(0, 20000, 40000, 40000))
p19_ = Ns_(outline=L19_, site={"sewer": (30000, 60000)}, rooms=[])
c19_ = Ns_(routes={}, warnings=[], sources={})
cd15_.route(c19_, p19_, [(10000, 15000), (16000, 10000), (43000, 17000), (50000, 25000)], main_min=100)
assert all(cd15_._outside(s_[:2], L19_.buffer(300)) < 1 for rt_ in c19_.routes["D"] for s_ in rt_.segments), c19_.routes["D"]
#   温暖地の青果と生ごみ庫の空調は面積で分ける。寒冷地は変えない
assert [os_.ac_kw("寿司作業室", a_, warm=True) for a_ in (16.2, 16.99, 17.02)] == [3.6, 4.0, 4.0] and os_.ac_kw("寿司作業室", 16.2, True) == 2.5      # 嬉野
assert [os_.ac_kw("青果作業室", a_, warm=True) for a_ in (44, 51.8, 56, 96)] == [10.0, 12.5, 12.5, 20.0]
assert [os_.ac_kw("生ごみ庫", a_, warm=True) for a_ in (11, 12.2, 16, 18)] == [2.8, 2.8, 4.0, 5.6] and os_.ac_kw("生ごみ庫", 12.2) == 5.6
#   「W1900xD750xH700」の書き方のフードも読み、建物条件に写し間違えた1台は詳細図の寸法に直す
from unittest import mock as mock19_
h19_ = store_air.hood_dims([(0, 0, "惣菜作業室"), (0, 500, "換気フード"), (0, 300, "W1900xD750xH700"), (4000, 500, "換気フード"), (4000, 300, "W1200xD1350xH500")])
assert [(h_["w"], h_["d"]) for h_ in h19_["惣菜作業室"]] == [(1900, 750), (1200, 1350)], h19_
v19_ = [{"room": "惣菜作業室", "x": 0, "y": 0, "m3h": 0, "label": "フード", "hood": [[1350, 1200], [1120, 850]]}]
with mock19_.patch.object(store_air, "read_hoods", return_value=h19_):
    n19_ = engine._detail_hoods(Ns_(detail_plans=["x"]), Ns_(rooms=[]), Ns_(vent_units=v19_))
assert v19_[0]["hood"][1] == [750, 1900] and any("直して計算" in t_ for t_ in n19_), (v19_, n19_)
#   風量が空の換気扇は、過去の店の回数で室の大きさから決める。大きく違う風量は知らせる
for q19_, ok19_ in ((0, True), (450, False)):
    g19_ = Room(id=0, poly=box(0, 0, 4000, 3050), name="生ごみ庫", use="storage")
    d19_ = design.design_rooms(Ns_(rooms=[g19_]), design.Options(owner="trial", warm=True, sprinkler=False, vent_units=[
        {"room": "生ごみ庫", "x": 4000, "y": 1000, "m3h": q19_, "label": "EX-20EH5", "at": [2000, 1500], "wall": True}]))[0][0]
    assert (290 <= d19_.exhaust_m3h <= 310) is ok19_ and any("大きく違います" in w_ for w_ in d19_.warnings) is not ok19_, (d19_.exhaust_m3h, d19_.warnings)

# 桜井粟殿の答え合わせ: 公共桝に最も近い所で届かなければ、最終桝を建物の角へ移す。落としどころ版は 1/150 まで緩めてから中継ポンプ槽にする
pl20_ = Plan(rooms=rs15_, walls=[], texts=[], fixtures=[], outline=box(0, 0, 70000, 60000))
def dr20_(dep_, gentle_, yards_=(), sewer_=(-15000, -50000)):
    pl20_.site, pl20_.single_relay, pl20_.gentle_sewer, pl20_.low_yards = {"sewer": sewer_}, True, gentle_, list(yards_)
    r_ = Ns_(warnings=[], sources={}, routes={})
    od14_.drain(r_, pl20_, [((70000, 55000), 60), ((70000, 20000), 60), ((40000, 0), 30)], sewer_depth=dep_, start_depth=0.5)
    return r_, [k for k, v in r_.sources.items() if any(n_.startswith("最終桝") for n_ in v)][0], sum("中継ポンプ槽（屋外" in n_ for v in r_.sources.values() for n_ in v)
n20_, c20_, g20_, p20_ = dr20_(3.0, False), dr20_(2.1, False), dr20_(1.7, True), dr20_(1.7, False)
assert (n20_[2], c20_[2], g20_[2], p20_[2]) == (0, 0, 0, 1), (n20_[1:], c20_[1:], g20_[1:], p20_[1:])
assert n20_[1][0] < 1000 and c20_[1][0] > 69000 and g20_[1][0] > 69000, (n20_[1], c20_[1], g20_[1])
assert abs(g20_[0].sewer_profile[1] - 1 / 150) < 1e-9 and g20_[0].sewer_gentle and c20_[0].sewer_profile[1] == 0.01
assert not LineString([c20_[1], (-15000, -50000)]).intersects(box(0, 0, 70000, 60000)) and any("100A" in s_[2] for rt_ in p20_[0].routes["D"] for s_ in rt_.segments if "圧送" in s_[2])
#   低い荷受場の手前には落差桝を置き、起点は浅いままにする（滝沢 桝12）。放流先までの接続管が低い地盤を通るときも同じ（都農）。落とすと届かなければ置かずに知らせる
yd20_ = [{"name": "荷受場", "box": [66000, 28000, 78000, 40000], "gl": -0.85}]
for y20_, dep20_, want20_ in ((yd20_, None, 1), (yd20_, 2.1, 0), ([dict(yd20_[0], box=[-20000, -45000, 40000, -30000], gl=-1.6)], None, 1)):
    r20_ = dr20_(dep20_, False, y20_)[0]
    assert sum("落差桝" in n_ for v_ in r20_.sources.values() for n_ in v_) == want20_ and (want20_ or any("届きません" in w_ for w_ in r20_.warnings)), (want20_, r20_.warnings)
    lo20_ = sc_._low_yard_sewers(r20_, y20_)
    assert len(lo20_) == 1 and (lo20_[0][1] >= lo20_[0][2] - 0.005) == bool(want20_) and r20_.sewer_profile[0] == 0.5, (lo20_, r20_.sewer_profile)
#   冷ケースの長い横主管: 緩めれば全部収まる店だけ、孔のまま外へ出す。法令順守版と、1系統でも収まらない店は梁の下
for len20_, md20_, want20_ in (((69, 47), "practice", 0.005), ((55, 41), "practice", 1 / 150), ((86, 66), "practice", None), ((69, 47), "law", None)):
    c20b_ = Ns_(owner_standard="trial", drawing_mode=md20_, drain_start_depth=0.5, slab_t=0.15, beam_sleeves=[(0, 0)], drain_under_beam=0.0)
    r20_ = Ns_(warnings=[], sources={}, routes={"D": [Rt14_("D", (i_, 0), [], [((i_, 0), (i_, m_ * 1000), "D 冷ケース 100A 1/100 床下")]) for i_, m_ in enumerate(len20_)]})
    engine._case_gentle(r20_, c20b_)
    got20_ = getattr(r20_, "case_gentle", {})
    assert set(got20_.values()) == ({want20_} if want20_ else set()) and len(sc_.case_under_beam(r20_, c20b_)) == (0 if want20_ else 2), (len20_, md20_, got20_)
    assert all((f"1/{1 / want20_:.0f}" if want20_ else "1/100") in s_[2] for rt_ in r20_.routes["D"] for s_ in rt_.segments)
#   梁下通しで外へ出す系統は緩めない（御所）。範囲で指定した店は、範囲の外の系統だけを緩める（日向日知屋）
for beam20_, want20_ in (([(0, 0), (1, 0)], set()), ([(0, 0)], {(1, 0)}), ([], {(0, 0), (1, 0)})):
    c20b_ = Ns_(owner_standard="trial", drawing_mode="practice", drain_start_depth=0.5, slab_t=0.15, beam_sleeves=None, drain_under_beam=0.45)
    r20_ = Ns_(warnings=[], sources={}, under_beam={"need": [(0.66, 100, a_) for a_ in beam20_]},
               routes={"D": [Rt14_("D", (i_, 0), [], [((i_, 0), (i_, 48000), "D 冷ケース 100A 1/100 床下")]) for i_ in range(2)]})
    engine._case_gentle(r20_, c20b_)
    assert set(getattr(r20_, "case_gentle", {})) == want20_ and {rt_.source for rt_ in r20_.routes["D"] if "1/100" not in rt_.segments[0][2]} == want20_, (beam20_, want20_)
#   便所の排水は男・女・便房ごとに出し、掃除流しは隣の便所にまとめる
rm20_ = [rm15_(0, "客用トイレ(男)", "toilet", 0, 0, 3000, 3000), rm15_(1, "客用トイレ(女)", "toilet", 3000, 0, 6000, 3000), rm15_(2, "掃除用具庫", "storage", 6000, 0, 7000, 1000)]
g20b_ = engine._by_room(Ns_(rooms=rm20_), [Ns_(x=1000, y=1000, room_id=0), Ns_(x=4500, y=1000, room_id=1), Ns_(x=6500, y=500, room_id=2)], 8000)
assert sorted(sorted(t_.room_id for t_ in q_) for q_ in g20b_) == [[0], [1, 2]], g20b_
#   補助散水栓: ほかの物で全部包める物は残さない
fh20_ = design._place_hydrants(pl15_, 15000, area=[r_ for r_ in rs15_ if r_.use != "shop"], spots=[rs15_[1], rs15_[2], rs15_[4]])
a20_ = uu_([r_.poly for r_ in rs15_ if r_.use != "shop"])
cov20_ = lambda ts_: a20_.difference(uu_([Point(t_.x, t_.y).buffer(15000, 64) for t_ in ts_])).area
assert all(cov20_([t_ for t_ in fh20_ if t_ is not q_]) > cov20_(fh20_) + 1 for q_ in fh20_)

# 都農の答え合わせ: 避ける範囲（冷凍機置場の基礎など）と建物の下を通らずに、放流先まで汚水管を回す
def av21_(avoid_, sewer_=(95000, 65000), boundary_=()):
    pl20_.site, pl20_.single_relay, pl20_.gentle_sewer, pl20_.low_yards, pl20_.sewer_avoid, pl20_.site_boundary = {"sewer": sewer_}, True, False, [], avoid_, list(boundary_)
    r_ = Ns_(warnings=[], sources={}, routes={})
    od14_.drain(r_, pl20_, [((70000, 55000), 60), ((70000, 20000), 60), ((40000, 0), 30)], septic=True, start_depth=0.5)
    return r_, [LineString(s_[:2]) for rt_ in r_.routes["D"] for s_ in rt_.segments]
bx21_ = [[78000, 45000, 90000, 75000]]
hit21_ = lambda ls_, b_: sum(l_.intersection(box(*b_)).length for l_ in ls_)
assert hit21_(av21_([])[1], bx21_[0]) > 10000
r21_, l21_ = av21_(bx21_)
assert hit21_(l21_, bx21_[0]) == 0 and hit21_(l21_, [500, 500, 69500, 59500]) == 0 and any("sewer_avoid" in w_ for w_ in r21_.warnings), r21_.warnings
assert any(l_.distance(Point(95000, 65000)) < 1 for l_ in l21_)
#   敷地の中で回れる道がないときは、まっすぐ引いて知らせる。放流先が範囲の中にあるときは、その範囲を数えない
r21_ = av21_([[78000, -9000, 90000, 75000]], boundary_=[(-5000, -9500), (99000, -9500), (99000, 75500), (-5000, 75500)])[0]
assert any("見つからない" in w_ for w_ in r21_.warnings), r21_.warnings
assert not any("見つからない" in w_ for w_ in av21_([[90000, 60000, 99000, 70000]])[0].warnings)
#   公共桝の深さが分かる店でも、範囲を避けたまま、足りなければ落としどころ版だけ1/150を試す
pl20_.sewer_avoid, pl20_.site_boundary = bx21_, []
for dep21_, gen21_, want21_ in ((3.0, False, (0.01, 0)), (1.35, True, (1 / 150, 0)), (0.9, True, (0.01, 1))):
    r21_, _, rel21_ = dr20_(dep21_, gen21_, sewer_=(95000, 65000))
    ls21_ = [LineString(s_[:2]) for rt_ in r21_.routes["D"] for s_ in rt_.segments]
    assert (r21_.sewer_profile[1], rel21_) == want21_ and hit21_(ls21_, bx21_[0]) == 0, (dep21_, r21_.sewer_profile, rel21_)
pl20_.sewer_avoid, pl20_.site_boundary = [], []
#   トラックヤードの排水ピットから側溝への自然流下と、給水引込みの口径
r21_ = Ns_(warnings=[], sources={}, routes={})
od14_.trackyard_gravity(r21_, (0, 0), (25000, 0), 0.85)
assert "200A" in r21_.routes["RD"][0].segments[0][2] and "GL-1.40m" in r21_.warnings[0], r21_.warnings
for q21_, w21_ in ((0, "CW 50A"), (40, "CW 40A")):
    r21_ = Ns_(warnings=[], sources={}, routes={})
    od14_.water_entry(r21_, pl20_, (-20000, 0), (0, 5000), size=q21_)
    assert all(s_[2].startswith(w21_) for s_ in r21_.routes["CW"][0].segments)
for bad21_ in (dict(sewer_avoid=[[5, 0, 1, 1]]), dict(site_points={"trackyard_pit": (0, 0)}), dict(site_points={"trackyard_pump": (0, 0), "trackyard_pit": (0, 0), "trackyard_ditch": (1, 0)})):
    try:
        BuildingConditions(**bad21_)
    except ValueError:
        continue
    raise AssertionError(f"入れ方の誤りを見逃した: {bad21_}")
#   テナント事務室には空調機を置かない（TRIAL だけ）
for own21_, n21_ in (("trial", 0), ("", 1)):
    g21_ = Room(id=0, poly=box(0, 0, 3700, 2000), name="テナント事務室", use="office")
    d21_ = design.design_rooms(Ns_(rooms=[g21_]), design.Options(owner=own21_, warm=True, sprinkler=False))[0][0]
    assert len(d21_.indoor_units) == n21_, (own21_, d21_.indoor_units, d21_.warnings)
#   便房の換気の下限は広さで分ける（日向日知屋 5.0m2・都農 4.6m2 は 130、6.2m2 の店は 160）
for a21_, q21_ in ((4.62, 130), (5.0, 130), (6.24, 160)):
    g21_ = Room(id=0, poly=box(0, 0, 2000, a21_ * 500), name="福祉型便房", use="toilet")
    assert design.design_rooms(Ns_(rooms=[g21_]), design.Options(owner="trial", warm=True, sprinkler=False))[0][0].exhaust_m3h == q21_, (a21_, q21_)
# 嬉野 A-09: 図面の桝を中継ポンプ槽へ自然流下で集め、公設桝まで圧送する。低い荷受場の下を通る桝は落差桝にする
r21_ = Ns_(warnings=[], sources={}, routes={}, marks=[])
od_.drain_pits(r21_, [dict(no=1, xy=[0, 0], to=2), dict(no=2, xy=[10000, 0], to="sewer")], (20000, -30000), [((0, 1000), 8)], sewer_depth=0.3,
               relay=(20000, 0), via=[(20000, -10000)], yards=[dict(name="荷受場", box=[2000, -1000, 8000, 1000], gl=-0.85)])
s21_ = r21_.routes["D"][0].segments
assert [q_[:2] for q_ in s21_ if "圧送" in q_[2]] == [((20000, 0), (20000, -10000)), ((20000, -10000), (20000, -30000))], s21_
assert ((10000, 0), (20000, 0)) in [q_[:2] for q_ in s21_] and any("中継ポンプ槽" in n_ for n_ in r21_.sources[(20000, 0)])
d21_ = {q_[0]: q_[3] for q_ in r21_.pit_table}
assert d21_[1] >= 0.85 + ru_.YARD_COVER + 0.075 and abs(d21_[2] - d21_[1] - 0.1) < 0.011 and any("落差桝" in n_ for n_ in r21_.sources[(0, 0)]), d21_
assert not any("管底の深さの照合" in w_ for w_ in r21_.warnings)
# 旧形式の .jwc: 線・円・文字・点とレイヤ名を、用紙上の mm で読む。並びが違うファイルは止める
import struct as st21_
b21_ = bytearray(2421)
b21_[:9] = b"jw_cad(c)"
h21_ = b",".join([b"1", b"1", b"1", b"1"] + [b"0"] * 26 + [b"518"])
b21_[200:200 + len(h21_)] = h21_
st21_.pack_into("<22H", b21_, 1731, *[20] * 11, *[30] * 11)
st21_.pack_into("<16f", b21_, 1797, *[100.0] * 16)
b21_ += st21_.pack("<4f3B3x", 0, 0, 518, 0, 1, 2, 0x12) + st21_.pack("<3fH3i3B3x", 259, 0, 51.8, 10000, 0, 9000000, 0, 1, 2, 0)
b21_ += st21_.pack("<4fI2B2x", 0, 0, 10, 0, 0, 1, 0x12) + "倉庫".encode("cp932") + b"\0" + st21_.pack("<2f2B2x", 518, 518, 0, 1)
n21_ = bytearray(256 * 8 + 16 * 16)
n21_[8 * 0x12:8 * 0x12 + 4] = "室名".encode("cp932")
f21_ = os.path.join(tempfile.mkdtemp(), "a.jwc")
open(f21_, "wb").write(b21_ + n21_)
j21_ = {e_.kind: e_ for e_ in jr_.read(f21_).entities}
assert abs(j21_["line"].data[2] - 841) < 0.01 and (j21_["line"].group, j21_["line"].layer) == (1, 2) and j21_["text"].text == "倉庫" and j21_["text"].data[4:6] == (2.0, 3.0)
assert abs(j21_["arc"].data[2] - 84.1) < 0.01 and abs(j21_["arc"].data[4] - math.pi / 2) < 1e-6 and abs(j21_["point"].data[1] - 841) < 0.01
assert jr_.read(f21_).layer_names[(1, 2)] == "室名" and jr_.read(f21_).scales[0] == 100
open(f21_, "ab").write(b"x")
try:
    jr_.read(f21_)
    assert False, "並びの違う .jwc を読んだ"
except ValueError:
    pass
# 嬉野の答え合わせ: 2.6m型のヘッドの売場は、柱2スパンをまとめて等分する（落としどころ版の TRIAL だけ）
g21_ = Room(id=0, poly=box(0, 0, 30000, 30000), name="店舗", use="shop")
gr21_ = ([0, 7500, 15000, 22500, 30000], [0, 7500, 15000, 22500, 30000])
n21_ = {pr_: design._sp_column_grid(g21_, 2600, gr21_, pair=pr_) for pr_ in (False, True)}
assert (len(n21_[False]), len(n21_[True])) == (96, 80), {k_: len(v_) for k_, v_ in n21_.items()}
gx21_, gy21_ = [np21_ for np21_ in g21_._sp_grid]
assert max(b_ - a_ for a_, b_ in zip(gx21_, gx21_[1:])) ** 2 + max(b_ - a_ for a_, b_ in zip(gy21_, gy21_[1:])) ** 2 <= 5200 ** 2
for law21_, sp21_, w21_ in ((False, 2.6, 80), (True, 2.6, 96), (False, 2.8, 64)):
    d21_ = design.design_rooms(Ns_(rooms=[g21_], grid_lines=gr21_), design.Options(owner="trial", warm=True, sprinkler=True, sp_radius=sp21_, law=law21_))[0][0]
    assert d21_.sp_heads == w21_, (law21_, sp21_, d21_.sp_heads)
#   柱の間隔が 5.4m の店（滝沢・十和田東）は、2.6m型でも1スパンごとのまま
gr22_ = ([5400 * k_ for k_ in range(7)],) * 2
g22_ = Room(id=0, poly=box(0, 0, 32400, 32400), name="店舗", use="shop")
assert [len(design._sp_column_grid(g22_, 2600, gr22_, pair=pr_)) for pr_ in (False, True)] == [144, 144]
#   冷ケースの出口に使う基礎梁の孔: 正面と売場に面した外壁の孔は使わない
pl21_ = Ns_(outline=box(0, 0, 60000, 40000), rooms=[Room(id=0, poly=box(0, 6000, 40000, 40000), name="店舗", use="shop"), Room(id=1, poly=box(0, 0, 20000, 6000), name="風除室", use="corridor"),
                                                  Room(id=2, poly=box(40000, 0, 60000, 40000), name="倉庫", use="storage")])
assert cd15_.back_holes(pl21_, [(10000, 0), (50000, 0), (0, 20000), (60000, 20000)]) == [(60000, 20000)]
assert cd15_.back_holes(pl21_, [(10000, 0)]) == [(10000, 0)]
#   低い荷受場の床下を通る桝と、その上流の桝をやめる。やめた桝の近くの孔も使わない
ps21_ = [dict(no=1, xy=[30000, 20000], to=2), dict(no=2, xy=[30000, 10000], to=3), dict(no=3, xy=[10000, 10000], to=4), dict(no=4, xy=[10000, 0], to="sewer")]
yd21_ = [dict(name="荷受場", box=[12000, 5000, 20000, 15000], gl=-0.85)]
k21_ = od_.skip_yard_pits(ps21_, yd21_, [[29000, 15000], [9000, 9000]])
assert [p_["no"] for p_ in k21_[0]] == [3, 4] and k21_[1] == [[9000, 9000]] and k21_[2] == [1, 2], k21_
assert od_.skip_yard_pits(ps21_, yd21_, [[29000, 15000]])[2] == [] and od_.skip_yard_pits([dict(p_, inv=-1.0) for p_ in ps21_], yd21_, [])[2] == []
#   冷ケースの主管は外壁に沿わせず、孔へまっすぐ当てる
r21_ = Ns_(warnings=[], sources={}, routes={})
pl21_.site = {"sewer": (70000, 0)}
o21_ = cd15_.route(r21_, pl21_, [(39000, 30000), (39000, 35000)], sleeves=[(60000, 20000)], main_min=100)
assert o21_[0][0] == (60000, 20000) and ((39000, 20000), (60000, 20000)) in [s_[:2] for s_ in r21_.routes["D"][0].segments], r21_.routes["D"][0].segments
r21_ = Ns_(warnings=[], sources={}, routes={})
assert len(cd15_.route(r21_, pl21_, [(39000, 10000), (39000, 30000)], sleeves=[(60000, 20000)], main_min=100)) == 1 and len(r21_.routes["D"]) == 1      # 同じ孔なら1本に
#   入隅の出口: 室内の管の端がずれていても、その系統の太さで屋外へ出す
r21_.routes = {"D": [Rt14_("D", (0, 0), [], [((300, 300), (5000, 300), "D 100A 1/100")])]}
assert od_._pipe_at(r21_, (0, 0)) == 100 and od_._pipe_at(r21_, (9000, 0)) == 0
print("OK")

# 月寒店: 「Ｃ・Ｈ」の見出しで縮尺のかかった内部仕上表、搬入口の用途、図面のSPなしの室
_T = [(0, 60000, "室名"), (60000, 60000, "Ｃ・Ｈ"), (-2000, 58000, "店舗"), (60000, 58000, "平均"), (60000, 57500, "５．２４８"),
      (-2000, 56000, "生ｺﾞﾐ庫"), (60000, 56000, "２．５０"), (-2000, 54000, "消火ﾎﾟﾝﾌﾟ庫"), (60000, 54000, "３．００")]
_ft = finish_table.parse_texts(_T)
assert _ft.lookup("店舗", 1).ceiling_h == 5.248 and _ft.lookup("生ごみ庫", 1).ceiling_h == 2.5 and _ft.lookup("ポンプ室", 1).ceiling_h == 3.0
from setsubi_draw import analyze as _an
assert _an.classify_use("搬入口") == "storage" and _an.classify_use("荷捌き(搬入口)") == "outdoor"
print("OK 月寒")

# 月寒店の答え合わせ: 小型店の値を延べ面積の近い店で2組に分ける
from setsubi_draw import owner_std as _os, design as _ds, engine as _en
assert [_os.small_tier(a_) for a_ in (1986, 2400, 2600, 2999.92, 3000, 5784)] == [1, 1, 2, 2, 0, 0]
assert _os.small_shop_fans(1487.03) == (2, 2980) and _os.small_shop_fans(1906.27)[0] == 3
assert [_os.ac_kw(n_, a_, 2) for n_, a_ in (("精肉作業室", 44.5), ("事務室", 38.2), ("休憩室", 52.0), ("寿司作業室", 16.2), ("生ごみ庫", 10.9), ("常温室", 11.9), ("青果作業室", 34.5), ("鮮魚作業室", 44.2), ("惣菜作業室", 44.5))] == [7.1, 10, 7.1, 3.6, 2.5, 2.2, 7.1, 10, 14]
assert _os.rate_m3h("休憩室", 52.0, 2)[0] >= 156 and _os.rate_m3h("休憩室", 52.0, 2)[0] < _os.rate_m3h("休憩室", 52.0)[0]
_g103 = ([i_ * 10300 for i_ in range(6)], [i_ * 8100 for i_ in range(6)])
assert _ds._wide_pitch(_g103, 2600) == 3000 and _ds._wide_pitch(([i_ * 7500 for i_ in range(6)], _g103[1]), 2600) is None and _ds._wide_pitch(None, 2600) is None
#   トラップ付きの桝は、器具のトラップがない系統の出口だけに置く
_dry = Ns_(label=rules.FIXTURES["floor_drain"][0]); _wet = Ns_(label=rules.FIXTURES["wc_tank"][0])
_R = Ns_(sources={}, warnings=[], routes={"D": [Rt14_("D", (0, 0), [], [((0, 0), (0, -1000), "D 100A"), ((5000, 0), (5000, -1000), "D 100A")])]})
_en._trap_pits(_R, Ns_(outline=box(-100, 0, 9000, 9000)), [((0, 0), [_dry], None), ((5000, 0), [_dry, _wet], None)])
assert _R.sources == {(0, -500): ["屋外桝（トラップ付き・間接排水の出口）"]} and len(_R.warnings) == 1
print("OK 月寒の答え合わせ")

# 札幌屯田店の答え合わせ: 延べ約3,000m2 の小型店は、月寒と札幌屯田の2店の機器表に合わせる
assert [_os.ac_kw(n_, a_, 2) for n_, a_ in (("精肉作業室", 33.1), ("事務室", 21.3), ("休憩室", 32.0), ("寿司作業室", 17.3), ("青果作業室", 38.2), ("鮮魚作業室", 39.8), ("生ゴミ庫", 12.2))] == [7.1, 7.1, 7.1, 4.0, 10, 10, 2.5]
assert _os.small_shop_fans(1906.27) == _os.small_shop_fans(2031.82) == (3, 2710)
assert [_os.small2_vent(n_) for n_ in ("客用トイレ（男）", "客用トイレ(女)", "福祉型便房", "生ゴミ庫", "トイレ前通路", "テナント事務室", "倉庫", "惣菜冷蔵庫", "鮮魚冷凍庫")] == [370, 420, 160, 330, None, None, None, None, None]
assert [_os.rate_m3h(n_, a_, 2)[0] for n_, a_ in (("休憩室", 32.0), ("休憩室", 52.0), ("事務室", 21.3), ("事務室", 38.2))] == [130, 160, 120, 120]
assert _os.work_m3h("精肉作業室", 33.1, 2.7, False, 2)[0] == 270 and _os.work_m3h("精肉作業室", 60, 2.7, False, 2)[0] == 360 and _os.work_m3h("精肉作業室", 33.1, 2.7, False)[0] == 280
#   客用便所の排気: 作業室側への道に惣菜作業室があれば正面、なければ作業室側
def _wc_out(sozai_y):
    rs_ = [Room(id=i_, poly=box(*b_), name=n_, use=u_) for i_, (n_, u_, b_) in enumerate((("売場", "shop", (0, 10000, 40000, 40000)), ("風除室", "corridor", (0, 0, 10000, 10000)), ("客用トイレ(男)", "toilet", (10000, 0, 16000, 10000)),
           ("惣菜作業室", "workroom", (40000, sozai_y, 50000, sozai_y + 10000)), ("精肉作業室", "workroom", (40000, 10000 - sozai_y, 50000, 20000 - sozai_y)), ("通路", "corridor", (16000, 0, 40000, 10000))))]
    pl_ = Ns_(rooms=rs_, outline=box(0, 0, 50000, 40000), warm_inlets=[], small_inlets=[])
    o_ = Ns_(small=2, ventilation=True, store_transfer=None, vent_units=[dict(room="客用トイレ(男)", x=13000, y=0, m3h=None, label="天井換気扇", at=[13000, 5000], assumed=True)])
    _sa.small_layout(pl_, Ns_(supply_fans=None, store_transfer=None), o_, "law")
    return [(v_["x"], v_["y"]) for v_ in o_.vent_units if v_["room"].startswith("客用")][0]
from setsubi_draw import store_air as _sa
assert _wc_out(0) == (13000, 0) and _wc_out(10000)[0] == 50000, (_wc_out(0), _wc_out(10000))
print("OK 札幌屯田の答え合わせ")

# 箕面森町店: 売場の有圧換気扇の風量は、0 と未記入（None・項目なし）を同じに扱う。法令順守版が 0 で割って止まらない
from setsubi_draw import store_air as _sa, modes as _mo
_fan = lambda **k_: dict({"room": "売場", "x": 0.0, "y": 5000.0, "label": "有圧換気扇", "wall": True, "design_model": True}, **k_)
_q = [[v_["m3h"] for v_ in _vent("売場", "shop", vent_units=[f_]).vent_units] for f_ in (_fan(), _fan(m3h=None), _fan(m3h=0), _fan(m3h=1230))]
assert _q == [[_mo.shop_fan_m3h(300)]] * 3 + [[1230]], _q
assert _vent("売場", "shop", vent_units=[_fan(m3h=0, assumed=True)]).vent_units[0]["m3h"] == _os.SHOP_EA_MAX_M3H
assert _sa.blank_shop_m3h(1906.27, 2) == _os.small_shop_fans(1906.27)[1] and _sa.blank_shop_m3h(3808.2) == 2540
_opt = _ds.Options(sprinkler=False, owner="trial", vent_units=[_fan(m3h=0)])
_pl = Ns_(rooms=[Room(id=0, poly=box(0, 0, 30000, 10000), name="売場", use="shop")], outline=box(0, 0, 30000, 10000))
_dd, _tm = _ds.design_rooms(_pl, _opt); _w = []
_sa.fill_shop_exhaust(_pl, _dd, {"OA": []}, _opt, _w)
assert _w and _dd[0].exhaust_m3h >= _dd[0].vent_req_m3h, (_w, _dd[0].exhaust_m3h)
print("OK 箕面森町")

# 三田店: 建物の床下にある図面の汚水桝へ、近い器具の排水をじかにつなぐ。基礎梁の孔は外壁の線の上に寄せる
_ob = box(0, 0, 40000, 20000)
_p3 = Ns_(outline=_ob, rooms=[Room(id=0, poly=box(0, 0, 20000, 20000), name="倉庫", use="storage")], fire_lines=[], party_walls=[])
_p3.indoor_pits = outdoor.indoor_pits(_p3, [dict(no="M1", xy=[10000, 10000]), dict(no="M2", xy=[500, 5000]), dict(no="M3", xy=[-3000, 5000])])
assert _p3.indoor_pits == [(10000.0, 10000.0)]                       # 外壁の近く（1m以内）と外の桝は含めない
assert outdoor.exit_at(_p3, (10000, 10000)) == (10000.0, 10000.0) and outdoor.exit_at(_p3, (300, 5000)) == (0.0, 5000.0)
_g1, _g2, _g3 = [Ns_(x=9000, y=11000)], [Ns_(x=11000, y=9500)], [Ns_(x=1500, y=5000)]
_o3 = _en._drain_outlets(_p3, [_g1, _g2, _g3], [(0, 5000)])
assert sorted((p_, len(g_), f_) for p_, g_, f_ in _o3) == [((0.0, 5000.0), 1, True), ((10000.0, 10000.0), 2, False)], _o3
#   法令順守版は、桝リストの管底が深い桝はその深さから流す。公設桝に届かなくなる店は、これまでどおり起点から計算し直す
_pt = lambda sd_: (lambda r_: (outdoor.drain_pits(r_, [dict(no=1, xy=[0, 0], to=2, gl=0, inv=-0.7), dict(no=2, xy=[10000, 0], to="sewer", gl=0, inv=-0.8)],
                                                  (20000, 0), [((0, 1000), 8)], sewer_depth=sd_), {k_: v_ for k_, _, _, v_ in r_.pit_table})[1])(Ns_(sources={}, warnings=[], routes={}, marks=[]))
assert _pt(1.0) == {1: 0.71, 2: 0.81}, _pt(1.0)
assert _pt(0.85)[1] < 0.7
print("OK 三田")

# 三田店の答え合わせ: 売場の25kWの空調が図の印で足りなければ足す、事務室・喫煙室の排気は作業室側の外壁、補助散水栓は1か所に置き換えられる2か所を残さない
u16_, w16_ = os_.shop_ac_count(un15_(16), sh15_(4261.7), True, True)
assert len(u16_) == 18 and [a_["x"] for a_ in u16_[16:]] == [None, None] and "2 組を足し" in w16_
assert len(os_.shop_ac_count(un15_(16), sh15_(4261.7), False, True)[0]) == 16                       # 法令順守版は知らせるだけ
assert len(os_.shop_ac_count([dict(a_, at=[[0, 0]]) for a_ in un15_(16)], sh15_(4261.7), True, True)[0]) == 16   # 室内機まで描かれた店は図のまま
assert [os_.side_vent(n_) for n_ in ("事務室", "喫煙室", "休憩室", "客用トイレ(男)", "テナント事務室")] == [True, True, False, False, False]
_pw = Ns_(outline=box(0, 0, 40000, 30000), party_walls=[], rooms=[Room(id=0, poly=box(0, 10000, 34000, 30000), name="店舗(1)", use="shop"), Room(id=1, poly=box(34000, 5000, 40000, 25000), name="青果作業室", use="workroom"),
                                                                  Room(id=2, poly=box(10000, 0, 16000, 5000), name="風除室", use="corridor")])
_oa = Ns_(ac_units=u16_[:16] + [dict(room="青果作業室", x=40000, y=20000, kw=12.5)] + u16_[16:], vent_units=[dict(x=40000, y=18900)])
_en._roof_units(_pw, _oa)
_new = [(a_["x"], a_["y"]) for a_ in _oa.ac_units[17:]]
assert len(_new) == 2 and all(x_ == 40000 and abs(y_ - 20000) >= 1149 and abs(y_ - 18900) >= 1000 for x_, y_ in _new) and abs(_new[0][1] - _new[1][1]) >= 1149, _new
import numpy as _np
_S = _np.array([[x_, 0.0] for x_ in range(0, 21)]); _cd = [(Point(0, 0), 0), (Point(20, 0), 0), (Point(10, 0), 0)]
_C = _np.array([[p_.x, p_.y] for p_, _ in _cd])
from setsubi_draw import design as _dg
assert [p_.x for p_, _ in _dg._fewer_hydrants(_cd[:2], _cd, _np.array([True] * 3), _S, _C, 10, 0)] == [10.0]
assert len(_dg._fewer_hydrants(_cd[:2], _cd, _np.array([True] * 3), _S, _C, 10, 1)) == 2             # 図面の位置は動かさない
print("OK 三田の答え合わせ")

# 箕面森町の答え合わせ: 温暖地の大きい店の換気は床面積×係数の切上げ、惣菜のフードは角ダクト、長い冷ケースの主管は2つの孔へ、公共桝は現況測量図の候補から選ぶ
from setsubi_draw import owner_std as osM_, sizing as szM_, case_drain as cdM_, outdoor as odM_
assert [osM_.work_m3h(n_, a_, 2.7, True)[0] for n_, a_ in (("青果作業室", 52.79), ("鮮魚作業室", 50.96), ("寿司作業室", 17.02), ("精肉作業室", 46.96), ("惣菜作業室", 54.77))] == [430, 410, 140, 380, 440]
assert [osM_.m2_m3h(n_, a_)[0] for n_, a_ in (("客用トイレ(男)", 14.17), ("客用トイレ(女)", 17.02), ("従業員トイレ(女)", 12.42), ("生ごみ庫", 11.78), ("福祉型便房", 5.04), ("福祉型便房", 4.62), ("福祉型便房", 6.24),
                                                       ("テナント事務室", 7.4))] == [360, 430, 320, 300, 130, 130, 160, 60]
assert osM_.m2_m3h("トイレ前通路", 20) is None and osM_.m2_m3h("検収作業室", 20, True) is None and osM_.m2_m3h("事務室", 30) is None
assert osM_.work_m3h("鮮魚作業室", 50, 2.7, False)[0] == math.ceil(osM_.VENT_ACH_WORK * 50 * 2.7 / 10) * 10
assert [szM_.hood_duct_size(q_, True) for q_ in (390, 1350, 1550, 1750)] == ["φ200", "300x300", "350x350", "350x350"]
gb_ = lambda w_: [Room(id=0, poly=box(0, 0, w_, 4000), name="生ごみ庫", use="storage")]
assert (osM_.smoking_warm(gb_(3000)), osM_.smoking_warm(gb_(4500)), osM_.smoking_warm([])) == (1100, 800, 800)
gM_ = [(10000, y_) for y_ in (0, 7000, 14000, 40000, 47000, 54000, 61000)]
assert sorted(len(k_) for k_ in cdM_.split_long(gM_, [(30000, 0), (30000, 61000)])) == [3, 4]
assert cdM_.split_long(gM_, [(30000, 0)]) == [gM_] and cdM_.split_long(gM_[:3], [(30000, 0), (30000, 61000)]) == [gM_[:3]]
assert sorted(len(k_) for k_ in cdM_.split_long(gM_, [(30000, 0)], [(30000, 61000)])) == [3, 4]      # 空いた孔が1つなら、室の排水が使った孔も候補にする
pM_ = Ns_(rooms=[Room(id=0, poly=box(80000, 0, 90000, 60000), name="作業室", use="workroom")], outline=box(0, 0, 90000, 60000))
cM_ = lambda **k_: Ns_(**{**dict(sewer_candidates=[[-20000, 30000, -2.2, "左の桝"], [110000, 30000, 2.0, "右の高い人孔"], [130000, 60000, -5.0, "右の低い人孔"]], site_points={}), **k_})
assert odM_.pick_sewer(pM_, cM_())[:2] == ((130000.0, 60000.0), 6.2)
assert odM_.pick_sewer(pM_, cM_(site_points={"sewer": (0, 0)})) is None and odM_.pick_sewer(pM_, cM_(sewer_candidates=[])) is None
print("OK 箕面森町の答え合わせ")

# 日南平野店の答え合わせ: 倉庫が裏の壁の中ほどまである店の端の壁、正面側の補助散水栓、エアー搬送ファン、小さい冷ケースの系統
from setsubi_draw import case_drain as _cd
_box = lambda i_, x0, y0, x1, y1, n_, u_: Room(id=i_, poly=box(x0, y0, x1, y1), name=n_, use=u_)
#   売場の裏の壁は角から 37m だけで、中ほど（43m）は倉庫。奥の列が倉庫の L 字で、右が作業室
_n = [_box(0, 0, 0, 37000, 71000, "店舗(1)", "shop"), _box(1, 37000, 8000, 67000, 60000, "店舗(2)", "shop"), _box(2, 37000, 60000, 86000, 71000, "倉庫", "storage"),
      _box(3, 67000, 8000, 79000, 60000, "惣菜作業室", "workroom"), _box(4, 79000, 0, 86000, 60000, "通路", "corridor"),
      _box(5, 37000, 0, 42000, 8000, "風除室", "corridor"), _box(6, 42000, 0, 50000, 8000, "客用トイレ", "toilet"), _box(7, 50000, 0, 79000, 8000, "事務室", "office")]
_pn = Plan(rooms=_n, walls=[], texts=[], fixtures=[], outline=uu_([r_.poly for r_ in _n]))
_pn.site = {"front": (40000, -20000)}
_e = _sa._shop_end(_pn)
assert _e and _e[0].length == 71000 and _e[0].centroid.x == 0 and (_e[2].x, _e[2].y) == (0, 71000) and _e[1].centroid.y == 71000, _e
#   給気口は、倉庫が裏の壁の中ほどより先まである店では正面側の角から並べ、排気扇に近ければ今までの並びに戻す
_in = _sa._end_inlets(_e[2], _e[0], [(0, 60000), (0, 35000)], [], front=True)
assert [round(p_[1]) for p_ in _in] == [18400, 14800, 11200, 7600, 4000], _in
assert [round(p_[1]) for p_ in _sa._end_inlets(_e[2], _e[0], [(0, 60000)], [])] == [44000, 40000, 36000, 32000, 28000]
assert _sa._end_inlets(_e[2], _e[0], [(0, 5000)], [], front=True) == _sa._end_inlets(_e[2], _e[0], [(0, 5000)], [])
_ax = lambda warm_, pts_: [(t_.x, t_.y) for t_ in _ds.design_rooms(_pn, _ds.Options(warm=warm_, aux_points=pts_, **kw15_))[1]["SP"] if t_.label == "補助散水栓"]
_back = [[80000, 58000], [80000, 45000], [80000, 30000]]
_got = _ax(True, _back)
assert _got[:3] == [tuple(p_) for p_ in _back] and len(_got) > 3 and len(_ax(False, _back)) == 3, _got
assert all(r_.poly.difference(uu_([Point(p_).buffer(15000, 64) for p_ in _got])).area < 1e6 for r_ in (_n[5], _n[6]))
assert len(_ax(True, _back + [[43000, 9000]])) == 4                    # 正面側も描かれていれば足さない
assert [_os.air_movers(a_, True) for a_ in (1487, 3808, 4209, 4922)] == [3, 3, 5, _os.air_movers(4922)] and _os.air_movers(4209) == _os.air_movers(4209, False) != 5
_big, _far = [(i_ * 2000, 0) for i_ in range(6)], [(60000, 0), (62000, 0)]
assert sorted(map(len, _cd._join_small([_big, [(18000, 0)], _far]))) == [2, 7] and _cd._join_small([[(0, 0)]]) == [[(0, 0)]]
print("OK 日南平野")

# 山鹿店の答え合わせ: 印のないフードのファン、鮮魚の空調、余裕の小さい店の中継ポンプ槽とその位置
_yh = [{"room": "惣菜作業室", "w": w_, "d": d_, "typo": False, "x": x_, "y": y_} for w_, d_, x_, y_ in ((750.0, 2100.0, 51000, 3000), (1300.0, 1200.0, 53000, 3000), (1190.0, 1050.0, 56000, 5000))]
_yv = lambda: [{"room": "惣菜作業室", "x": 0, "y": 3000, "m3h": 0, "label": "フライヤー", "hood": [750, 2100], "at": [1000, 3000]},
               {"room": "惣菜作業室", "x": 0, "y": 3600, "m3h": 0, "label": "スチコン", "hood": [1300, 1200], "at": [3000, 3000]}]
def _yf(room_, extra_=()):
    v_ = _yv() + list(extra_)
    with mock19_.patch.object(store_air, "read_hoods", return_value={"惣菜作業室": _yh}):
        n_ = engine._detail_hoods(Ns_(detail_plans=["x"]), Ns_(rooms=[Room(id=0, poly=room_, name="惣菜作業室", use="workroom")], outline=box(0, 0, 40000, 30000)), Ns_(vent_units=v_))
    return v_, n_
_v, _n1 = _yf(box(0, 0, 9000, 9000))
assert len(_v) == 3 and _v[2]["at"] == [[6000, 5000]] and store_air.unit_m3h(_v[2]) == 1350 and any("1台（1,350 m3/h）足しました" in t_ for t_ in _n1), (_v, _n1)
assert _v[2]["x"] == 0 and all(abs(_v[2]["y"] - y_) >= os_.HOOD_OUTLET_PITCH - 50 for y_ in (3000, 3600)), _v[2]
assert _yf(box(0, 0, 5000, 9000))[0][2]["at"] == [[4475, 5000]]           # 文字が引出し線の先にあって室の外に出たら、室の中へ戻す
assert len(_yf(box(0, 0, 9000, 9000), [{"room": "惣菜作業室", "x": 0, "y": 4200, "m3h": 0, "label": "器具洗浄機", "hood": [1050, 1190], "at": [6000, 5000]}])[0]) == 3   # 印が全部ある店はそのまま
assert [os_.ac_kw("鮮魚作業室", a_, warm=True) for a_ in (54.5, 53.6, 51.0, 48.2)] == [12.5, 12.5, 12.5, 10.0]
def _yr(depth_, outs_, gentle_=True, pump_=False, cross_=None, **k_):
    r_ = Ns_(routes={}, sources={}, warnings=[])
    od_.drain(r_, Ns_(outline=box(0, 0, 100000, 60000), texts=[], other_texts=[], site={"sewer": [104000, 30000]}, single_relay=True, gentle_sewer=gentle_, sewer_pump=pump_, sewer_crossings=cross_ or []), outs_, sewer_depth=depth_, perim_min=150, trunk=True, **k_)
    return [k2_ for k2_, v_ in r_.sources.items() if any("中継ポンプ槽" in n_ for n_ in v_)], r_
_one = [((20000, 0), 20), ((60000, 0), 20)]             # どちらも正面を通って右へ流れる。右の端まで 110m
_d0 = ru16_.PIT_START_DEPTH + 1.12 + 0.03            # 最長 112m と、公共桝までの約3m がちょうど届く深さ
_yx = [{"name": "側溝", "line": [[102500, 0], [102500, 60000]], "bottom": 1.3}]       # 最終桝と公共桝の間の側溝。管の上端とのすき間は約0.1m
_pt, _rr = _yr(_d0 + 0.15, _one, cross_=_yx)
assert len(_pt) == 1 and math.dist(_pt[0], (60000 + ru16_.RELAY_AFTER * 1000, 0)) < 2000 and any("余裕が約" in w_ for w_ in _rr.warnings), (_pt, _rr.warnings)
assert _yr(_d0 + 0.15, _one)[0] == []                                               # 途中で交わる物がなければ、余裕が小さくても自然流下（岩出市西野・敷戸）
assert _yr(_d0 + 0.15, _one, False, cross_=_yx)[0] == []                                        # 法令順守版は自然流下のまま
_nr = _yr(_d0 + 0.32, _one)                                                           # 余裕が今宿・上熊本くらいあれば自然流下のまま、注意だけ出す
assert _nr[0] == [] and any("余裕は約0.3" in w_ for w_ in _nr[1].warnings), _nr[1].warnings
assert not any("余裕は約" in w_ for w_ in _yr(_d0 + 1.5, _one)[1].warnings)
assert _yr(_d0 + 1.5, _one, pump_=True)[0] == _pt and _yr(None, _one, False, True)[0] == _pt   # 建物条件 sewer_pump でポンプを選べる（公共桝の深さが分からない店でも）
_pt = _yr(0.6, _one + [((60000, 60000), 20)])[0]                                      # 両側から流れ込むときは、公共桝に近い端に置く
assert len(_pt) == 1 and abs(_pt[0][1] - 30000) < 1500 and _pt[0][0] >= 100000, _pt
print("OK 山鹿の答え合わせ")

# ---------------- 敷戸: 屋外機が外壁から少し離れていても、冷媒管の起点は建物に接するセルになる ----------------
_sk = _rt.Grid(NS_(outline=box(0, 0, 8000, 6000), rooms=[NS_(id=0, use="workroom", poly=box(100, 100, 7900, 5900))], beam_lines=[], fire_lines=[]))
_sr = _sk.outside_cells_near(_sk.cell(-330, 3000))
assert all(_sk.cost[c_[0] + 1, c_[1]] != _sk.cost[c_] for c_ in _sr) and not _rt.build_tree(_sk, _sr, [NS_(x=4000, y=3000)])[2], _sr
print("OK 敷戸の作図で見つけた直し")
# 大町店の答え合わせ: 九州の3区画の店の流水検知装置、孔の指定がない店の冷ケースの系統、雨水の外周の主管
_z3 = Ns_(rooms=[Ns_(id=i_, area_m2=a_, poly=box(i_ * 10000, 0, i_ * 10000 + 10000, 10000)) for i_, a_ in enumerate((2646, 1674, 1243, 110))])
_g3 = lambda n_: [[Ns_(room_id=i_)] for i_ in range(n_)]
assert len(engine._pack_zones(_z3, _g3(3))) == 2 and len(engine._pack_zones(_z3, _g3(3), own=os_.SP_OWN_ZONE)) == 3
assert len(engine._pack_zones(_z3, _g3(4), own=os_.SP_OWN_ZONE)) == 3                 # 小さい区画は隣とまとめる
_cb = BuildingConditions(fire_use="4", total_area=5735.79, floors_above=1, owner_standard="trial")
assert [os_.sp_own_zone(dataclasses.replace(_cb, prefecture=p_)) for p_ in ("佐賀県", "奈良県", "")] == [1000.0, 0.0, 0.0]
from setsubi_draw import case_drain as cd_
_main = [(x_, 8000 * k_) for k_ in range(3) for x_ in (0, 7000, 14000)]
_far = [(14000, 16000 + 9800)]
assert len(cd_._join_small([_main, _far], cd_.CASE_SPLIT_RUN)) == 1                    # 離れた1か所は近くの系統へ
assert len(cd_._join_small([_main, [(14000, 16000 + 13000)]], cd_.CASE_SPLIT_RUN)) == 2     # 12m より遠ければ別の系統
assert len(cd_._join_small([[(8000 * i_, 0) for i_ in range(8)], [(56000 + 9800, 0)]], 30000)) == 2   # つなぐと長すぎるときも別の系統
def _rr2(site_, **k_):
    r_ = Ns_(warnings=[], sources={}, routes={})
    od_.rain(r_, Ns_(outline=box(0, 0, 60000, 40000), rooms=[], texts=[], site=site_), downspouts=[(x_, 40000) for x_ in (5000, 20000, 35000, 50000)], roof_area=1600, **k_)
    return r_, [s_ for t_ in r_.routes["RD"] for s_ in t_.segments]
_m, _ms = _rr2({"rain": (-20000, 40000), "sewer": (90000, 0)}, main_note="*")
assert any(b_ == (-20000, 40000) and l_.startswith(f"RD {od_.rain_size(1600)}A") for _, b_, l_ in _ms) and len(_m.routes["RD"]) == 1, _ms
_m, _ms = _rr2({"sewer": (90000, 0)}, main_note="*")                                 # 放流先が分からない店は、公共汚水桝へつながず知らせる
assert not any(b_ == (90000, 0) for _, b_, _ in _ms) and any("位置が分からない" in w_ for w_ in _m.warnings)
assert len(_rr2({}, ditch=True)[0].routes["RD"]) == 4                                  # rain_route="ditch" は竪樋ごとに直結
assert not os_.rain_direct(_cb) and os_.rain_direct(dataclasses.replace(_cb, rain_route="ditch"))
try:
    dataclasses.replace(_cb, rain_route="side"); raise SystemExit("rain_route の間違いを見逃した")
except ValueError:
    pass
print("OK 大町の答え合わせ")

# 間々田店の答え合わせ: 意匠図の時期で分ける喫煙室と倉庫の給気口、深さを仮定した公共桝のポンプの線、通路の床排水の分け方
assert [os_.smoking_warm(gb_(w_), d_) for w_, d_ in ((4500, "2019-03-18"), (4500, "2019-10-31"), (4500, "2019-11-19"), (4500, ""), (3000, "2019-10-29"), (3000, "2019-12-25"), (3000, "2020-03-30"))] == [1000, 1000, 800, 800, 1100, 1100, 800]
assert [os_.store_inlet_n(a_, d_, 4) for a_, d_ in ((5454.66, "2019-03-18"), (5735.79, "2019-05-06"), (5454.66, "2020-01-09"), (5454.66, ""), (0, "2019-03-18"))] == [3, 3, 4, 4, 3]      # 2019年7月までは面積によらず3か所（伊勢・玉津・三田・山鹿）
assert [_en._depth_assumed(Ns_(sewer_depth=s_, site_assumed=t_, sewer_depth_assumed=g_)) for s_, t_, g_ in
        ((2.6, "公共汚水桝を仮定した。管底 GL-2.60m も仮定。", None), (2.6, "公共汚水桝の位置は仮定。", None), (0, "管底は仮定", None), (2.6, "人孔のふたの測量値から、管底 GL-2.60m と仮定", False), (2.6, "管底 GL-2.60m も仮定", False), (2.6, "", True))] == [True, False, False, False, True, True]
def _yg(depth_):
    r_ = Ns_(routes={}, sources={}, warnings=[])
    od_.drain(r_, Ns_(outline=box(0, 0, 100000, 60000), texts=[], other_texts=[], site={"sewer": [104000, 30000]}, single_relay=True, gentle_sewer=True, sewer_depth_assumed=True), _one, sewer_depth=depth_, perim_min=150, trunk=True)
    return any("中継ポンプ槽" in n_ for v_ in r_.sources.values() for n_ in v_), r_.warnings
assert _yg(_d0 + 0.45)[0] and any("は仮定" in w_ and "間々田" in w_ for w_ in _yg(_d0 + 0.45)[1]) and not _yg(_d0 + 0.85)[0]
_mr = [Room(id=0, poly=box(20000, 0, 24000, 30000), name="通路", use="corridor"), Room(id=1, poly=box(24000, 0, 34000, 30000), name="惣菜作業室", use="workroom")]
_mp = Ns_(rooms=_mr, outline=box(0, 0, 34000, 30000), fire_lines=[])
_mt = lambda ys_, lab_=ru16_.FIXTURES["floor_drain"][0]: [Ns_(x=22000, y=y_, room_id=0, label=lab_, load=2) for y_ in ys_]
_mc = _en._cut_aisle(_mp, (34000, 29000), _mt((2000, 6000, 20000, 25000)), [(34000, 3000)])
assert [t_.y for t_ in _mc[0]] == [20000, 25000] and _mc[1][0] == (34000, 3000) and [t_.y for t_ in _mc[1][1]] == [2000, 6000], _mc
assert _en._cut_aisle(_mp, (34000, 29000), _mt((20000, 25000)), [(34000, 3000)]) is None                       # 短くならなければ分けない
assert _en._cut_aisle(_mp, (34000, 29000), _mt((2000, 25000), "大便器"), [(34000, 3000)]) is None               # 床排水だけの群に限る
assert _en._cut_aisle(_mp, (34000, 29000), _mt((2000, 25000)), []) is None
assert _en._cut_aisle(_mp, (34000, 29000), _mt((2000, 25000)), [(34000, 3000)], lambda free_: [(34000, 3000)]) is None       # 冷ケースの横主管が使う孔は取らない
assert _en._cut_aisle(_mp, (34000, 29000), _mt((2000, 25000)), [], used=[(34000, 3000)])[1][0] == (34000, 3000)            # 空いた孔がなければ、近い室の排水が使う孔へまとめる
assert _en._cut_aisle(_mp, (34000, 29000), _mt((14000, 25000)), [], used=[(34000, 9000)]) is None                          # 短くなる分が小さければ、まとめない
print("OK 間々田の答え合わせ")

# 敷戸店の答え合わせ: 天井内の換気扇2台、狭い事務室の空調、製氷機、低い地盤へ出る汚水管、敷地境界に合わせた雨水の主管と壁ごとの直結
_wr = [Ns_(use="storage", area_m2=307, name="倉庫"), Ns_(use="workroom", area_m2=371, name="惣菜作業室"), Ns_(use="shop", area_m2=2448, name="店舗(1)")]
_wc = BuildingConditions(fire_use="4", total_area=3422.01, floors_above=1, owner_standard="trial", design_date="2019-03-11", prefecture="大分県")
assert os_.work_ceiling(_wc, _wr, True) == (2, 1540)                                    # 敷戸の答え 1,460×2
assert os_.work_ceiling(dataclasses.replace(_wc, design_date="2020-01-09"), _wr, True) == os_.work_ceiling(None, _wr, True) == (3, os_.WORK_CEILING_EA_WARM)
assert os_.work_ceiling(dataclasses.replace(_wc, work_ceiling_fans=[[0, 0]] * 4), _wr, True) == (4, os_.WORK_CEILING_EA_WARM)       # 図面に印がある店は、その数
assert [os_.ac_kw("事務室", a_, warm=True) for a_ in (16.4, 24.7, 35.0)] == [4.0, 7.1, 7.1]
_ip = Ns_(texts=[Ns_(text="製氷機", x=5000, y=100), Ns_(text="製氷機", x=5000, y=-9000), Ns_(text="製氷機詳細図参照", x=30000, y=100)],
          rooms=[Room(id=0, poly=box(0, 0, 40000, 30000), name="店舗", use="shop")])
assert _en._ice_machines(_ip) == 1 and [f_.kind for f_ in _ip.rooms[0].fixtures] == ["ice"] and _en._ice_machines(_ip) == 0       # 建物の外と詳細図の案内は拾わない。2回足さない
_lp = Ns_(outline=box(0, 0, 40000, 30000))
assert od_.low_ground_exits(_lp, [{"name": "左の外周", "box": [-2000, 0, 100, 30000], "gl": -0.9}], [(0, 5000), (40000, 5000)]) == [((0, 5000), 0.9 + ru16_.PIT_START_DEPTH, "左の外周")]
assert od_.low_ground_exits(_lp, None, [(0, 5000)]) == []
def _rs(site_, **kw_):
    r_ = Ns_(routes={}, sources={}, warnings=[])
    od_.rain(r_, Ns_(outline=box(0, 0, 40000, 30000), rooms=[], site={"rain": (20000, -9000)}, site_boundary=site_, snow_drop_roof=False), downspouts=[(0, 15000), (40000, 15000)], roof_area=800, main_note="x", **kw_)
    return [k_ for k_, v_ in r_.sources.items() if any(n_.startswith("雨水桝") for n_ in v_)], r_
_near = [[-9000, -20000], [41300, -20000], [41300, 40000], [-9000, 40000]]
assert sorted(p_[0] for p_ in _rs([])[0]) == [-1800, 41800] and sorted(p_[0] for p_ in _rs(_near)[0]) == [-1800, 41100]        # 境界が近い右だけ寄せる
_dr = _rs(_near, direct_boxes=[[-500, 0, 500, 30000]])[1]
assert sum(len(rt_.segments) == 1 for rt_ in _dr.routes["RD"]) >= 1 and any("直結しました" in w_ for w_ in _dr.warnings)
for bad_ in ({"low_grounds": [{"box": [0, 0, 1, 1], "gl": 0.9}]}, {"rain_ditch_boxes": [[0, 0, 1]]}):
    try:
        dataclasses.replace(_cb, **bad_); raise SystemExit("建物条件の間違いを見逃した")
    except ValueError:
        pass
print("OK 敷戸の答え合わせ")

# 雲南加茂店の作図: 床下の排水は柱の杭頭を避ける。雨水の主管は、反対に回れるならトラックヤードを横切らない
_ur = [Room(id=0, poly=box(0, 0, 20000, 10000), name="倉庫", use="storage")]
_up = Ns_(outline=box(0, 0, 20000, 10000), rooms=_ur, beam_lines=[], fire_lines=[], pile_caps=[(10000, 5000, 325)])
_ug = _rt.Grid(_up)
_ut = lambda: _rt.shortest(_ug, _ug.cell(5000, 5000), {_ug.cell(15000, 5000)})
_uh = lambda path_: min(math.dist(_ug.xy(c_), (10000, 5000)) for c_ in path_)
assert _uh(_ut()) < 325                                                                 # 排水のほかは、柱の真下も通る
_ug.cap_pen = 60.0
assert _uh(_ut()) >= 325 + ru16_.CAP_GAP
from setsubi_draw import selfcheck as sc_
_us = lambda y_: [Ns_(segments=[((5000, y_), (15000, y_), "D 100A 1/100")])]
assert sc_.cap_hits(_us(5000), [(10000, 5000, 325)]) == [(10000, 5000)] and not sc_.cap_hits(_us(5400), [(10000, 5000, 325)])
_uc = _en._outfall_clear(Ns_(rooms=[], outline=box(0, 0, 20000, 10000), fire_lines=[], pile_caps=[(10000, 0, 325)]), [Ns_(x=10000, y=1000)])
assert math.dist(_uc, (10000, 0)) >= 325 + ru16_.CAP_EXIT_GAP and _uc[1] == 0
try:
    dataclasses.replace(_cb, pile_caps=[[0, 0]]); raise SystemExit("pile_caps の間違いを見逃した")
except ValueError:
    pass
_uring = od_.Ring(od_.ring_of(Ns_(outline=box(0, 0, 60000, 40000)), 1.8))
_us0, _ut0 = _uring.proj((60000, 30000)), _uring.proj((30000, 0))
_uy = [{"name": "荷受場", "box": [60500, 5000, 70000, 15000], "gl": -0.85}]
assert od_.rain_way(_uring, _us0, _ut0, []) == _uring.fwd(_us0, _ut0)
assert od_.rain_way(_uring, _us0, _ut0, _uy)[0] != _uring.fwd(_us0, _ut0)[0]              # 近い向きは荷受場を横切るので、反対へ回す
assert od_.rain_way(_uring, _us0, _ut0, _uy + [{"name": "左", "box": [-9000, 5000, -500, 15000], "gl": -0.85}]) == _uring.fwd(_us0, _ut0)     # どちらも横切るなら近い方
print("OK 雲南加茂の作図")

# 伊勢店の答え合わせ: 倉庫の給気口の数、事務室と惣菜の空調、冷ケースの系統の分け方、屋外機を避けるポンプ槽
from setsubi_draw import case_drain as cd_is_
assert [os_.store_inlet_n(5634.66, d_, 4) for d_ in ("2019-01-16", "2019-08-13", "")] == [3, 4, 4]
assert [os_.ac_kw("事務室", a_, warm=True, date=d_) for a_, d_ in ((36.45, "2019-01-16"), (36.45, "2019-06-03"), (48.9, "2019-01-10"), (16.4, "2019-03-11"))] == [5.6, 7.1, 10.0, 4.0]
assert os_.ac_kw("事務室", 35.6, warm=True, chugoku=True, date="2019-01-29") == 12.5 and os_.ac_kw("惣菜作業室", 53, warm=True, tokai=True) == 12.5
assert os_.is_tokai(dataclasses.replace(warm_, prefecture="三重県")) and not os_.is_tokai(dataclasses.replace(warm_, prefecture="奈良県"))
_ig = [(20000, y_ * 1000) for y_ in (0, 5, 10, 25, 30, 35)]
assert len(cd_is_.split_long(_ig, [(-13000, 0)], [(20000, 90000)])) == 1 and len(cd_is_.split_long(_ig, [(-43000, 0)], [(20000, 90000)])) == 2      # 75m以下なら、室の排水が使った孔を取り合ってまで分けない（箕面森町の91mは分ける）
def _ip(units_):
    r_ = Ns_(routes={}, sources={}, warnings=[])
    od_.drain(r_, Ns_(outline=box(0, 0, 100000, 60000), texts=[], other_texts=[], site={"sewer": [104000, 64000]}, single_relay=True, ground_units=units_),
              [((0, 50000), 10), ((0, 20000), 10), ((30000, 0), 10), ((60000, 0), 10)], sewer_depth=0.8, perim_min=150, trunk=True)
    return next(k_ for k_, v_ in r_.sources.items() if any("中継ポンプ槽" in n_ for n_ in v_))
assert _ip([])[0] > 50000 and _ip([(101000, 5000 + 1500 * i_) for i_ in range(8)])[0] < 5000       # 右の壁に屋外機が並べば、槽は左の裏の側に置く
print("OK 伊勢の答え合わせ")

# 千代田店の答え合わせ: 九州の店の喫煙室、延べ面積で分ける倉庫の給気口と天井内の換気扇、時期で分ける精肉の空調、室内機まで描かれた店の組数
assert [os_.smoking_warm(gb_(w_), d_, True) for w_, d_ in ((3000, "2019-04-08"), (4500, "2019-06-03"), (4500, "2019-11-19"), (4500, ""))] == [1200, 1200, 800, 800]
_cy = BuildingConditions(fire_use="4", total_area=5355.5, floors_above=1, owner_standard="trial", design_date="2019-04-08", prefecture="佐賀県")
assert [os_.work_ceiling_n(dataclasses.replace(_cy, **k_)) for k_ in ({}, dict(total_area=5735.79), dict(design_date="2019-12-25"), dict(design_date=""), dict(cold_region=True))] == [2, 3, 3, 3, 3]
assert os_.is_kyushu(_cy) and not os_.is_kyushu(dataclasses.replace(_cy, prefecture="奈良県")) and os_.is_kinki(dataclasses.replace(_cy, prefecture="奈良県"))
assert [os_.ac_kw("精肉作業室", 50.9, warm=w_, date=d_) for w_, d_ in ((True, "2019-04-08"), (True, "2020-01-09"), (True, ""))] == [10.0, 12.5, 12.5]
_in34 = [dict(a_, at=[[0, 0], [1, 1]]) for a_ in un15_(17)]
assert len(os_.shop_ac_count(_in34, sh15_(3832.8), True, True)[0]) == 17 and len(os_.shop_ac_count(un15_(17), sh15_(3832.8), True, True)[0]) == 16      # 室内機まで描かれた店は減らさない
# 防火区画の線が外形の入隅の角で終わり、壁の厚さ（0.2m）だけ届かない図でも、区画を分ける。角から遠い線は分けない
_cn = Ns_(outline=__import__("shapely.geometry", fromlist=["Polygon"]).Polygon([(0, 0), (74000, 0), (74000, 71200), (41400, 71200), (41400, 78700), (0, 78700)]))
_cp = lambda y_, x_=41200: len(_en._compartments(Ns_(outline=_cn.outline, fire_lines=[LineString([(x_, 0), (x_, y_)])])))
assert _cp(71000) == 2 and _cp(71000, 40000) == 1 and _cp(50000) == 1
print("OK 千代田の答え合わせ")

# 雲南加茂店の答え合わせ: 中国地方の事務室の空調、両側から流れ込むポンプ槽を角へ寄せる、圧送を受ける桝
_ck = dataclasses.replace(_cy, prefecture="島根県")
assert os_.is_chugoku(_ck) and not os_.is_chugoku(_cy) and not os_.is_chugoku(dataclasses.replace(_ck, cold_region=True))
assert [os_.ac_kw(n_, a_, warm=True, chugoku=True) for n_, a_ in (("事務室", 35.6), ("事務室", 28.0), ("テナント事務室", 35.6))] == [12.5, 7.1, os_.ac_kw("テナント事務室", 35.6, warm=True)]
_ko = lambda sew_, tr_=True: (lambda r_: (od_.drain(r_, Ns_(outline=box(0, 0, 80000, 60000), texts=[], other_texts=[], site={"sewer": sew_}, single_relay=True, gentle_sewer=True, sewer_pump=True),
                                          [((20000, 0), 10), ((60000, 0), 10), ((80000, 20000), 10), ((80000, 45000), 10)], sewer_depth=2.6, perim_min=150, trunk=tr_), r_)[1])(Ns_(routes={}, sources={}, warnings=[]))
_kp = lambda r_, w_: [p_ for p_, v_ in r_.sources.items() if any(w_ in n_ for n_ in v_)]
_k1, _k2 = _ko([70000, -50000]), _ko([40000, -50000])
assert math.dist(_kp(_k1, "中継ポンプ槽")[0], (80000, 0)) < 4000 and math.dist(_kp(_k2, "中継ポンプ槽")[0], (80000, 0)) > 30000, (_kp(_k1, "中継ポンプ槽"), _kp(_k2, "中継ポンプ槽"))     # 角が遠ければ動かさない
assert math.dist(_kp(_k1, "圧送を受ける桝")[0], (70000, -50000)) <= ru16_.RELAY_RECEIVE * 1000 + 2
for _kr in (_k1, _ko([70000, -50000], False)):
    _kl = [q_ for q_ in _kr.routes["D"][-1].segments if "圧送" in q_[2]]
    assert len(_kl) == 1 and math.dist(_kl[0][0], (80000, 0)) < 4000 and math.dist(_kl[0][1], (70000, -50000)) < 4100, _kl                  # 圧送管は外周の管と重ねず、槽から直に
from setsubi_draw import store_air as sa_un_
_Pt = __import__("shapely.geometry", fromlist=["Point"]).Point
_ka, _kr2 = [_Pt(80000, y_) for y_ in range(6000, 40001, 1000)], [_Pt(80000, y_) for y_ in range(1000, 6000, 1000)] + [_Pt(x_, 0) for x_ in range(60000, 80000, 1000)]
_kf, _kc = (lambda p_: p_.y == 0), (lambda out_: lambda p_, h_: min([math.dist((p_.x, p_.y), q_) for q_ in out_ + h_] or [1e9]))
assert sa_un_._two_ceiling_fans(_ka, _kr2, _kf, _kc([])) == [(80000, 6000), (80000, 21000)]                      # 正面側の端の通路と、その15m奥
assert sa_un_._two_ceiling_fans(_ka, _kr2, _kf, _kc([(80000, 21000)]))[1] in [(80000, 20000), (80000, 22000)]     # 排気口の真上は避ける
assert sa_un_._two_ceiling_fans(_ka[:5], _kr2, _kf, _kc([])) == []                                               # 壁が短ければ、これまでの置き方
print("OK 雲南加茂の答え合わせ")

# 以前の店の描き直し（33店）: 汚水の出口の壁、桝の間隔、塀の回り込み、遠い受水槽の水抜き、公共桝までの余裕が小さい店の流し方
from shapely.geometry import Polygon as Pg_ij_
_ib = box(0, 0, 60000, 60000)                                                    # 正面 = 下の壁、裏 = 上の壁、右奥が倉庫
_ir = [Ns_(id=0, name="客用トイレ", use="toilet", poly=box(10000, 0, 14000, 4000)), Ns_(id=1, name="従業員トイレ", use="toilet", poly=box(45000, 52000, 48000, 55000))]
_ip = lambda back_: Ns_(rooms=_ir, outline=_ib, fire_lines=[], no_back_exit=back_)
_iw = [Ns_(x=46000, y=54000)]
assert _en._outfall_clear(_ip(False), _iw)[1] > 59000                             # これまで: いちばん近い裏の壁
assert _en._outfall_clear(_ip(True), _iw) == (60000, 54000)                       # TRIAL: 側面の壁へまっすぐ
assert _en._outfall_clear(_ip(True), [Ns_(x=12000, y=2000)])[1] < 100             # 正面の客用便所は正面のまま
assert _en._outfall_clear(_ip(True), [Ns_(x=25000, y=57000)])[1] < 60001 and _en._off_back_wall(_ip(True), (30000, 60000), (30500, 59000), lambda p_: False) is None
_if = Pg_ij_([(0, 0), (60000, 0), (60000, 60000), (40000, 60000), (40000, 75000), (39800, 75000), (39800, 60000), (0, 60000)])      # 厚さ200mmの塀が15m突き出す
assert max(q_[1] for q_ in od_.ring_of(Ns_(outline=_if), 1.0).coords) < 62000
assert max(q_[1] for q_ in od_.ring_of(Ns_(outline=Pg_ij_([(0, 0), (60000, 0), (60000, 60000), (40000, 60000), (40000, 75000), (25000, 75000), (25000, 60000), (0, 60000)])), 1.0).coords) > 75000       # 室のある出っ張りは残る
assert abs(od_.along_wall(Ns_(outline=_ib), (0, 60000), [(60000, 0), (0, 40000)]) - 21000) < 1100
_ir2 = lambda cross_: (lambda r_: (od_.drain(r_, Ns_(outline=box(0, 0, 80000, 60000), texts=[], other_texts=[], site={"sewer": (40000, -20000)}, single_relay=True, gentle_sewer=True, sewer_crossings=cross_),
                                             [((20000, 0), 10), ((60000, 0), 10)], sewer_depth=0.95, perim_min=150, trunk=False), r_)[1])(Ns_(routes={}, sources={}, warnings=[]))
_isw = lambda b_: [{"name": "側溝", "line": [[0, -10000], [80000, -10000]], "bottom": b_}]
_ipu = lambda r_: any("中継ポンプ槽" in n_ for v_ in r_.sources.values() for n_ in v_)
assert not _ipu(_ir2([])) and any("余裕は約" in w_ for w_ in _ir2([]).warnings)      # 余裕0.1m前後でも、交わる物がなければ自然流下（岩出市西野・敷戸）
assert _ipu(_ir2(_isw(0.5))) and not _ipu(_ir2(_isw(0.2)))                         # 側溝の下のすき間が 0.3m に足りなければ中継ポンプ槽（橿原豊田）
print("OK 以前の店の描き直し")

# 新唐津店の作図: 斜めの外壁の外へ出たヘッドを内側へ寄せる。図面の印の給気口は、計算の数と違っても印の位置に置く（指定した店だけ）
from setsubi_draw import design as ds_sk_
from setsubi_draw.model import Terminal as Tm_sk_
_so = __import__("shapely.geometry", fromlist=["Polygon"]).Polygon([(0, 0), (20000, 0), (20000, 10000), (0, 14000)])
_st = {"SP": [Tm_sk_("SP", 10000, 12600, 0, 1, "SPヘッド"), Tm_sk_("SP", 5000, 5000, 0, 1, "SPヘッド"), Tm_sk_("SP", 10000, 13000, 0, 1, "補助散水栓")]}
assert ds_sk_._heads_inside(Ns_(outline=_so), _st) == 1
assert _so.buffer(-290).contains(_Pt(_st["SP"][0].x, _st["SP"][0].y)) and (_st["SP"][1].x, _st["SP"][1].y) == (5000, 5000) and _st["SP"][2].y == 13000
_sg = ([i_ * 10800 for i_ in range(6)], [i_ * 10800 for i_ in range(6)])
_sp = [(x_ * 3640, y_ * 3640) for x_ in range(8) for y_ in range(8)]
assert ds_sk_._wide_pitch(_sg, 2600) == 3000 and ds_sk_._wide_pitch(_sg, 2600, ds_sk_._drawn_pitch(_sp)) is None
assert ds_sk_._drawn_pitch(_sp[:20]) == 0 and ds_sk_._wide_pitch(_sg, 2600, 2700) == 3000
print("OK 新唐津の作図")

# 新唐津店の答え合わせ: 図面に書いてある流水検知装置の系統数、空調ドレンの出口の集約、中継ポンプ槽のある店の冷ケースの出口、寿司作業室の空調
from setsubi_draw import engine as en_sk_, case_drain as cd_sk_, owner_std as os_sk_
_tx = lambda s_: Ns_(text=s_, x=0, y=0)
_pl = Ns_(texts=[], other_texts=[_tx("末端試験弁（４系統）")], rooms=[Ns_(name=n_) for n_ in ("店舗(2)", "風除室", "客用トイレ(男)", "倉庫")])
assert en_sk_.sp_systems(Ns_(), _pl)[0] == 4 and en_sk_.sp_systems(Ns_(sp_systems=2), _pl)[0] == 2 and en_sk_.sp_systems(Ns_(), Ns_(texts=[_tx("末端試験弁")])) == (0, "")
_sh = lambda *n_: [Tm_sk_("SP", 0, 0, i_, 1, "SPヘッド") for i_, k_ in enumerate(n_) for _ in range(k_)]
_pp = en_sk_._split_front(_pl, [_sh(5, 2, 1), _sh(0, 0, 0, 4)], 3)
assert [len(g_) for g_ in _pp] == [5, 4, 3] and {t_.room_id for t_ in _pp[2]} == {1, 2}
assert len(en_sk_._split_front(_pl, [_sh(5, 2, 1), _sh(0, 0, 0, 4)], 2)) == 2                # 数が足りていれば分けない
_go = en_sk_._gather_outlets([((x_ * 1000, 0), [0] * n_) for x_, n_ in ((0, 1), (5, 4), (30, 2), (45, 3), (100, 5), (200, 1))])
assert sorted((p_[0], len(g_)) for p_, g_ in _go) == [(5000, 5), (45000, 5), (100000, 5), (200000, 1)], _go
assert len(en_sk_._gather_outlets([((x_ * 50000, 0), [0]) for x_ in range(7)])) == 7           # 40mより離れた出口は、勾配が取れないのでまとめない
_bx = lambda *b_: box(*[v_ * 1000 for v_ in b_])
_cp = lambda site_: Ns_(outline=_bx(0, 0, 70, 60), texts=[], other_texts=[], site=site_, rooms=[
    Ns_(name="店舗", use="shop", poly=_bx(0, 0, 50, 50)), Ns_(name="通路", use="corridor", poly=_bx(50, 0, 70, 50)), Ns_(name="倉庫", use="storage", poly=_bx(0, 50, 70, 60))])
_cr = lambda site_: cd_sk_.route(Ns_(routes={}, sources={}, warnings=[]), _cp(site_), [(x_ * 1000, 40000) for x_ in (36, 40, 44)], main_min=100)[0][0]
assert _cr({"sewer": (20000, 65000)})[1] == 60000 and _cr({"sewer": (20000, 65000), "sewer_relay": (72000, 40000)})[0] == 70000      # 槽のある側の外壁へ出す
assert [os_sk_.ac_kw("寿司作業室", a_, warm=True) for a_ in (20.5, 17.0, 16.2)] == [5.6, 4.0, 3.6]
print("OK 新唐津の答え合わせ")

# 玉津店（豊後高田）の答え合わせ: 仕上表の外に残った文字、売場の排気扇に入れる客用トイレの分、阻集器の型番と実容量、中継ポンプ槽の位置
from setsubi_draw import finish_table as ft_tm_, modes as md_tm_, store_air as sa_tm_
_tt = ft_tm_.parse_texts(T + [(90000, -40000, "消し忘れ")])                # 遠くの1文字で図の幅が大きく見えても、縮尺のかかった図と取り違えない
assert [(r_.name, r_.ceiling_h) for r_ in _tt.rows] == [(r_.name, r_.ceiling_h) for r_ in ft.rows] and _tt.lookup("冷蔵庫1", 1).ceiling_h == 3.0
assert ft_tm_._drop_stray(T) == T                                        # 表の中の文字は除かない
assert md_tm_.shop_fan_m3h(4261.2, 960) == 3010 and md_tm_.shop_fan_m3h(3905.9, 950, 5) == 3320 and md_tm_.shop_fan_m3h(4261.2) == 2850      # 玉津 3,010×6、新唐津 3,320×5
_tc = BuildingConditions(fire_use="4", total_area=5627, floors_above=1, owner_standard="trial", design_date="2018-10-09", prefecture="大分県")
assert [os_.shop_fans_take_wc(dataclasses.replace(_tc, design_date=d_)) for d_ in ("2018-10-09", "2019-01-10", "2019-01-16", "2019-01-29", "")] == [True, True, False, False, False]
assert not os_.shop_fans_take_wc(dataclasses.replace(_tc, cold_region=True))
assert sa_tm_._shop_wc([Ns_(exhaust_m3h=q_, room=Ns_(use=u_, name=n_)) for q_, u_, n_ in ((410, "toilet", "客用トイレ(男)"), (160, "toilet", "福祉型便房"), (300, "toilet", "従業員トイレ(女)"), (999, "shop", "客用"))]) == 570
assert [os_.gt_label(n_) for n_ in ("精肉作業室", "惣菜作業室")] == ["65型・実容量50L", "100型・実容量100L"]
assert os_.gt_label("精肉作業室", 0, {"精肉": 80}) == "80L"                    # 図面に室ごとの容量があれば、その値だけ
def _yt(deep_, avoid_=((60000, -30000, 70000, -20000),)):
    r_ = Ns_(routes={}, sources={}, warnings=[])
    od_.drain(r_, Ns_(outline=box(0, 0, 100000, 60000), texts=[], other_texts=[], site={"sewer": [20000, -40000]}, single_relay=True, gentle_sewer=False, sewer_pump=True, sewer_avoid=[list(b_) for b_ in avoid_]),
              [((0, 55000), 20), ((30000, 0), 20), ((100000, 30000), 20)], sewer_depth=1.0, perim_min=150, deep=deep_)
    return [k_ for k_, v_ in r_.sources.items() if any("中継ポンプ槽" in n_ for n_ in v_)]
assert _yt([]) == _yt([((100000, 30000), 2.4)]) and len(_yt([])) == 1, (_yt([]), _yt([((100000, 30000), 2.4)]))      # 低い地盤へ深く出る出口があっても、ポンプ槽は公共桝に近い角のまま
print("OK 玉津の答え合わせ")

# 養父店の答え合わせ: 売場の排気扇に客用トイレの分を足すのは九州の店だけ、兵庫と古い店の空調、売場の組数、通り芯5.4mのヘッド、冷ケースの管と柱の基礎
from setsubi_draw import design as de_yb_
assert not os_.shop_fans_take_wc(dataclasses.replace(_tc, design_date="2018-09-27", prefecture="兵庫県")) and os_.shop_fans_take_wc(dataclasses.replace(_tc, prefecture=""))       # 養父 2,610×6
_yb = dict(warm=True, date="2018-09-27")
assert [os_.ac_kw(n_, a_, kinki=True, hyogo=True, **_yb) for n_, a_ in (("惣菜作業室", 48.7), ("事務室", 25.7), ("精肉作業室", 52.1), ("寿司作業室", 15.5))] == [14.0, 12.5, 12.5, 3.6]
assert [os_.ac_kw(n_, a_, **_yb) for n_, a_ in (("精肉作業室", 44.6), ("寿司作業室", 17.7), ("寿司作業室", 17.2))] == [10.0, 4.0, 3.6]                  # 岐南八剣・伊勢
assert os_.ac_kw("精肉作業室", 50.0, warm=True, date="2018-10-09", kyushu=True) == 10.0 and os_.ac_kw("精肉作業室", 50.0, warm=True, date="2019-01-29") == 10.0   # 玉津・雲南加茂
assert os_.is_hyogo(dataclasses.replace(_tc, prefecture="兵庫県")) and not os_.is_hyogo(dataclasses.replace(_tc, prefecture="大阪府"))
for a_, n_, d_ in ((3903.6, 17, "2018-09-27"), (3905.9, 17, "2019-01-10"), (2448.2, 11, "2019-03-11"), (3677.8, 16, "2018-09-12"), (4258.2, 18, "2019-01-16"), (3808.0, 16, "2019-08-02"), (4150.0, 17, "2019-10-17")):
    assert len(os_.shop_ac_count(un15_(10), sh15_(a_), True, True, False, d_)[0]) == n_, (a_, n_)
_yr = Ns_(poly=box(0, 0, 27000, 32400))
_yg = ([i_ * 5400 for i_ in range(6)], [i_ * 5400 for i_ in range(7)])
_y1, _y2 = (len(de_yb_._sp_column_grid(_yr, 2600, _yg, pair=True, warm=w_)) for w_ in (False, True))
assert _y1 == 120 and _y2 < 100, (_y1, _y2)
_ys = Ns_(poly=box(0, 0, 27000, 32400))                                   # 隣の売場の側へ出る割り方は使わない
assert all(_ys.poly.contains(Point(p_)) for p_ in de_yb_._sp_column_grid(_ys, 2600, _yg, pair=True, warm=True))
def _yc(caps_):
    p_ = _cp({"sewer": (20000, 65000), "sewer_relay": (72000, 40000)})
    p_.pile_caps = caps_
    return cd_sk_.route(Ns_(routes={}, sources={}, warnings=[]), p_, [(x_ * 1000, 40000) for x_ in (36, 40, 44)], main_min=100)[0][0]
_w0 = _yc([])
_w1 = _yc([(70000, _w0[1], 700)])
assert _w0[0] == _w1[0] == 70000 and 1100 <= abs(_w1[1] - _w0[1]) <= 1300, (_w0, _w1)      # 外壁の柱の基礎の幅＋0.4m だけ、平行にずらす
assert cd_sk_._l((0, 0), (10000, 5000), box(-9000, -9000, 19000, 19000), [(5000, 0, 500)]) == [((0, 0), (0, 5000)), ((0, 5000), (10000, 5000))]      # 室内の柱に当たらない折り方
print("OK 養父の答え合わせ")

# 岐南八剣店の答え合わせ: 2019年1月までの店の天井内の換気扇と喫煙室、岐阜の惣菜、休憩室と青果作業室の空調、水源の1.2倍の知らせ
_gn = BuildingConditions(fire_use="4", total_area=5091.65, floors_above=1, owner_standard="trial", design_date="2018-09-12", prefecture="岐阜県")
_gr = [Ns_(use="workroom", area_m2=405.0, name="惣菜作業室"), Ns_(use="storage", area_m2=681, name="倉庫")]
assert os_.work_ceiling(_gn, _gr, True) == (2, 2130)                                                                     # 答え 2,080×2
assert os_.work_ceiling(dataclasses.replace(_gn, work_ceiling_fans=[[0, 0]] * 3), _gr, True) == (3, 1420)                # 図に印がある店は、その数で割る
assert os_.work_ceiling(dataclasses.replace(_gn, total_area=5634.66, design_date="2019-01-16"), [Ns_(use="workroom", area_m2=555, name="惣菜作業室")], True) == (3, 1950)     # 伊勢 1,860×3
assert os_.work_ceiling(dataclasses.replace(_gn, design_date="2019-02-01"), _gr, True) == (2, 1690)                      # 2月からは前の決まりのまま
assert [os_.smoking_warm(gb_(3000), d_) for d_ in ("2018-09-12", "2019-01-16", "2019-01-29", "")] == [1200, 1200, 1100, 1100]
assert [os_.is_tokai(dataclasses.replace(_gn, design_date=d_)) for d_ in ("2018-09-12", "2019-11-19", "")] == [True, False, False]       # 関片倉（2019-11）は 14kW
assert [os_.ac_kw("休憩室", a_, warm=True) for a_ in (36.4, 40.0, 46.0, 54.5, 79.9)] == [7.1, 7.1, 10.0, 10.0, 14.0]
assert [os_.ac_kw("青果作業室", a_, warm=True) for a_ in (34.8, 44.0, 57.0, 98.5)] == [10.0, 10.0, 12.5, 20.0] and os_.ac_kw("青果作業室", 34.5, 2) == 7.1
assert os_.water_12(_gn) and not os_.water_12(dataclasses.replace(_gn, prefecture="奈良県")) and not os_.water_12(dataclasses.replace(_gn, owner_standard=""))
print("OK 岐南八剣の答え合わせ")
