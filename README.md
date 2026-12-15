# setsubi-draw（設備自動作図）第1版

建築平面図（DXF / ベクターPDF）から、給排水衛生・空調・換気・消防（スプリンクラー）の
配管・ダクトを自動で配置・作図し、DXF図面・プレビュー画像・設計計算書を出力します。

## 使い方
```bash
pip install ezdxf pymupdf shapely numpy matplotlib
python -m setsubi_draw 平面図.dxf -o out/
python -m setsubi_draw 平面図.pdf --scale 100 -o out/     # ベクターPDF（縮尺1/100）
```
主なオプション: `--wall-layers A-壁 A-柱`（壁レイヤ指定）/ `--building fireproof|fireproof_hs|other` /
`--no-sprinkler` / `--special`（特殊建築物）/ `--kitchen-kw 20` / `--ceiling 2.7` / `--grid 200`

## 処理の流れ
1. 読込 `io_input.py` : 壁線・文字・器具ブロック（DXF INSERT名や文字「大便器FV」「洗面器」「SK」等）
2. 室認識 `analyze.py` : 壁を太らせて結合、扉開口を小口/端点の対応で閉じ、室ポリゴン化。室名文字から用途判定
3. 設計 `design.py` : 室ごとに換気量（令20条の2/20条の3/20条の8）、冷房負荷（概算原単位）、室内機台数、
   衛生器具の負荷単位、スプリンクラーヘッド配置（規則13条の2, r=2.3m）を算定し、末端を配置
4. ルーティング `router.py` : 格子上のDijkstra。廊下優先・壁貫通/曲がりにペナルティ。PS/外壁/屋外機を起点に木を成長
5. サイズ決定 `sizing.py` : 給水=Hunter曲線+流速2m/s、排水=SHASE-S206負荷単位表+勾配、ダクト=風速法、SP=ヘッド数表、冷媒=能力別
6. 出力 `output.py` : 系統別レイヤ付きDXF（建築図の上に重ねる）、PNG、設計計算書(Markdown)

設計基準値はすべて `rules.py` に出典付きで集約。★印は要確認値。

## 動作確認
```bash
python samples/make_sample.py samples/sample_office.dxf
python -m setsubi_draw samples/sample_office.dxf -o out/
```
