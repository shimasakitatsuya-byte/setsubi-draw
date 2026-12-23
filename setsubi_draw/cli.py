"""コマンドライン

  python -m setsubi_draw 1F.dxf                         # 1フロア・既定条件
  python -m setsubi_draw --conditions 建物条件.json      # 建物条件ファイル（入力画面で作成）で全階
  python -m setsubi_draw 1F.dxf 2F.dxf 3F.dxf --use 15 --floors-above 3
"""
from __future__ import annotations
import argparse
import copy
import os
import time

from . import engine, modes, output
from .conditions import BuildingConditions, FloorInfo


def main(argv=None):
    ap = argparse.ArgumentParser(description="建築平面図から給排水衛生・空調・換気・排煙・消防の配管/ダクトを自動作図")
    ap.add_argument("inputs", nargs="*", help="各階の平面図 (.dxf / ベクター .pdf)。下の階から順に指定")
    ap.add_argument("-c", "--conditions", help="建物条件JSON（入力画面で保存したもの）")
    ap.add_argument("-o", "--out", default="out", help="出力フォルダ")
    ap.add_argument("--scale", type=lambda v: v if v == "auto" else float(v), default=100,
                    help="PDFの縮尺分母（1/100 → 100）。auto なら寸法文字から推定")
    ap.add_argument("--wall-layers", nargs="*", help="壁として扱うDXFレイヤ名")
    ap.add_argument("--use", help="消防法施行令別表第一の項（例: 15=事務所, 4=物販, 5ロ=共同住宅）")
    ap.add_argument("--area", type=float, help="延べ面積 [m2]")
    ap.add_argument("--floors-above", type=int)
    ap.add_argument("--structure", choices=["fireproof", "quasi", "other"])
    ap.add_argument("--spec", help="特記仕様書PDF（設備工事の●印・延床面積・構造などを自動で読み取る）")
    ap.add_argument("--spec-pages", type=int, nargs="*", help="特記仕様書のページ番号（1始まり）")
    ap.add_argument("--kitchen", nargs=2, action="append", metavar=("PDF", "室名"),
                    help="厨房機器の給排水設備図と平面図上の室名（複数指定可。ページは自動検出、縮尺1/50）")
    ap.add_argument("--finish", help="内部仕上表（JWW/DXF/PDF）: 室ごとの天井高を読み取る")
    ap.add_argument("--law", help="法規チェックリスト（JWW/DXF）: 排煙・換気の方針を読み取る")
    ap.add_argument("--page", type=int, default=1, help="平面図PDFのページ番号（1始まり）")
    ap.add_argument("--mode", choices=["law", "practice", "both"],
                    help="図面の種類: law=法令順守版、practice=落としどころ版、both=両方（出力フォルダの中に2つ作る）")
    ap.add_argument("--grid", type=float, default=200, help="ルーティング格子 [mm]")
    a = ap.parse_args(argv)

    cond = BuildingConditions.from_json(a.conditions) if a.conditions else BuildingConditions()
    if a.inputs:
        cond.floors = [FloorInfo(name=f"{i+1}F", level=i + 1, path=p) for i, p in enumerate(a.inputs)]
        if not a.conditions:
            cond.floors_above = len(a.inputs)
    if a.use:
        cond.fire_use = a.use
    if a.area:
        cond.total_area = a.area
    if a.floors_above:
        cond.floors_above = a.floors_above
    if a.structure:
        cond.structure = a.structure
    if a.spec:
        cond.spec_pdf = a.spec
        cond.spec_pages = a.spec_pages or []
    for pdf, room in a.kitchen or []:
        cond.kitchen_sheets.append(dict(path=pdf, room=room))
    if a.finish:
        cond.finish_table = a.finish
    if a.law:
        cond.law_checklist = a.law
    if not any(f.path for f in cond.floors):
        ap.error("平面図を指定してください")
    if a.mode and a.mode != "both":
        cond.drawing_mode = a.mode
    todo = [(cond, a.out)] if a.mode != "both" else []
    if a.mode == "both":
        for m, nm in modes.NAMES.items():
            c = copy.deepcopy(cond)
            c.drawing_mode = m
            todo.append((c, os.path.join(a.out, nm)))
    for c, out in todo:
        _draw(a, c, out)


def _draw(a, cond, out):
    t0 = time.time()
    B = engine.run_building(cond, res=a.grid, scale=a.scale, page=a.page - 1, wall_layers=a.wall_layers)
    if B.spec:
        print(f"特記仕様書の読取り: {B.spec.flags} / {B.spec.info}")
    files = output.export_all(B, out)
    for r in B.floors:
        need = [j.name for j in r.judgements.values() if j.required]
        print(f"{r.floor.name}: 室数 {len(r.plan.rooms)} / 必要設備 {need} / 系統 {list(r.routes)} / "
              f"区画貫通 {len(r.penetrations)} / 納まり要検討 {len(r.section)}")
    print(f"出力 {len(files)} ファイル → {out}  ({time.time()-t0:.1f}s)")
    for w in B.warnings:
        print("  !", w)


if __name__ == "__main__":
    main()
