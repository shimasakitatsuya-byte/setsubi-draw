"""コマンドライン:  python -m setsubi_draw 図面.dxf -o out/"""
from __future__ import annotations
import argparse
import os
import time

from . import design, engine, output


def main(argv=None):
    ap = argparse.ArgumentParser(description="建築平面図から給排水衛生・空調・換気・消防の配管/ダクトを自動作図")
    ap.add_argument("input", help="建築平面図 (.dxf / ベクター .pdf)")
    ap.add_argument("-o", "--out", default="out", help="出力フォルダ")
    ap.add_argument("--scale", type=float, default=100, help="PDFの縮尺分母（1/100 → 100）")
    ap.add_argument("--page", type=int, default=0, help="PDFのページ番号(0始まり)")
    ap.add_argument("--wall-layers", nargs="*", help="壁として扱うDXFレイヤ名")
    ap.add_argument("--building", default="fireproof", choices=["fireproof", "fireproof_hs", "other"])
    ap.add_argument("--no-sprinkler", action="store_true")
    ap.add_argument("--special", action="store_true", help="特殊建築物（令20条の2でN≦3）")
    ap.add_argument("--kitchen-kw", type=float, default=20.0)
    ap.add_argument("--ceiling", type=float, default=2.7)
    ap.add_argument("--grid", type=float, default=200, help="ルーティング格子 [mm]")
    a = ap.parse_args(argv)

    opt = design.Options(building=a.building, sprinkler=not a.no_sprinkler, special_building=a.special,
                         kitchen_kw=a.kitchen_kw, ceiling_h=a.ceiling)
    t0 = time.time()
    res = engine.run(a.input, opt, res=a.grid, scale=a.scale, page=a.page, wall_layers=a.wall_layers)
    os.makedirs(a.out, exist_ok=True)
    base = os.path.splitext(os.path.basename(a.input))[0]
    output.write_dxf(res, os.path.join(a.out, f"{base}_設備全体.dxf"))
    for g, systems in output.DRAWING_GROUPS.items():
        if any(s in res.routes for s in systems):
            output.write_dxf(res, os.path.join(a.out, f"{base}_{g}.dxf"), systems)
            output.write_png(res, os.path.join(a.out, f"{base}_{g}.png"), systems, f"{base} {g}設備 平面図（自動作図）")
    output.write_png(res, os.path.join(a.out, f"{base}_設備全体.png"), None, f"{base} 設備全体（自動作図）")
    output.write_report(res, os.path.join(a.out, f"{base}_設計計算書.md"), opt)
    print(f"室数 {len(res.plan.rooms)} / 系統 {list(res.routes)} / 警告 {len(res.warnings)} / {time.time()-t0:.1f}s")
    for w in res.warnings:
        print("  !", w)


if __name__ == "__main__":
    main()
