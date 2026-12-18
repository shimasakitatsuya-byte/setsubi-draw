from __future__ import annotations
from dataclasses import dataclass, field
from shapely.geometry import Polygon, LineString


@dataclass
class Text:
    x: float
    y: float
    text: str
    hint: bool = False      # 建物条件の label_hints（図面の文字より優先して室名にする）


@dataclass
class FixtureInsert:
    """平面図上の衛生器具（ブロック挿入や文字）"""
    kind: str          # rules.FIXTURES のキー
    x: float
    y: float
    source: str = ""


@dataclass
class Room:
    id: int
    poly: Polygon
    name: str = ""
    use: str = "unknown"      # rules.ROOM_USES のキー
    fixtures: list = field(default_factory=list)
    ceiling_h: float | None = None    # 図面の CH 記入または内部仕上表の天井高 [m]
    direct_ceiling: bool = False      # 直天（天井なし・スラブ現し）
    finish_note: str = ""             # 内部仕上表の備考（例: 集水桝設置）
    hood_count: int = 0               # 室内の「フード」の記載の数（飲食店の調理室。グロッサリア館 A-10-2 は12＝機械-08 のフード12台）
    merged_names: list = field(default_factory=list)   # 壁の欠落で統合された室の名前
    vent_table: dict | None = None    # 換気機器表の値 {"ea": 排気m3/h, "sa": 給気m3/h, "ids": [...]}
    # 面積表（法チェックリスト）の床面積 [m2]（壁芯）。図面の線（プレハブ・作業台）で室が割れて小さく読めた場合に使う
    area_table: float | None = None

    @property
    def area_m2(self) -> float:
        if self.area_table:
            return self.area_table
        return self.poly.area / 1e6


@dataclass
class Plan:
    walls: list[LineString]
    texts: list[Text]
    fixtures: list[FixtureInsert]
    rooms: list[Room] = field(default_factory=list)
    outline: Polygon | None = None
    source_path: str = ""
    source_type: str = "dxf"
    raw_lines: list[LineString] = field(default_factory=list)  # PDF入力時の背景描画用
    fire_lines: list[LineString] = field(default_factory=list)  # 防火区画線
    beam_lines: list[LineString] = field(default_factory=list)  # 梁（破線）
    smoke_lines: list[LineString] = field(default_factory=list)  # 防煙区画（垂れ壁）


@dataclass
class Terminal:
    """配管・ダクトの末端（器具・吹出口・ヘッドなど）"""
    system: str
    x: float
    y: float
    room_id: int
    load: float = 0.0      # 系統ごとの負荷（給水負荷単位/排水負荷単位/風量m3h/個数/kW）
    label: str = ""
    min_size: int = 0
    radius: float = 0.0    # 包括円の半径 [mm]（SPヘッド・補助散水栓・消火栓）


@dataclass
class Route:
    system: str
    source: tuple
    terminals: list[Terminal]
    # 区間: (p0, p1, 下流負荷, 口径表示)
    segments: list = field(default_factory=list)
    notes: list = field(default_factory=list)
