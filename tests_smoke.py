"""スモークテスト: python tests_smoke.py"""
import os, sys, subprocess, tempfile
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
print("OK")
