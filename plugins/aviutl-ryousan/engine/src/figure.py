"""図解の部品（文字・線・枠・矢印・曲線）を `.aup2` のオブジェクトにする（横の解説動画。決定 P41）。

線は「スクリプト制御」の中で描く。命令はプロジェクトの中に入るので、利用者の AviUtl2 に部品を入れなくてよく、
AviUtl2 で開いて点・太さ・色を数字で直せる。座標は画面の中心が 0,0、右と下がプラス（AviUtl2 と同じ）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .aup2 import encode_text

DRAW = {"X": "0.00", "Y": "0.00", "Z": "0.00", "Group": "1", "中心X": "0.00", "中心Y": "0.00", "中心Z": "0.00", "Group3": "1",
        "X軸回転": "0.00", "Y軸回転": "0.00", "Z軸回転": "0.00", "Group2": "1", "拡大率": "100.000", "縦横比": "0.000",
        "透明度": "0.00", "合成モード": "通常"}
FADE_IN, FADE_OUT = 0.3, 0.25

# 線を頭から伸ばして描く。S は折れ線の並び、G は描き始めをずらす秒（折れ線ごと）
LINE_LUA = """local S={%(lines)s}
local W=%(width)g
local C=0x%(color)s
local D=%(sec)g
local HEAD=%(head)g
local DASH=%(dash)g
local OUT=%(out)g
local CAP=%(cap)g
local a=math.min(1,math.max(0,(obj.totaltime-obj.time)/OUT))
local R=math.floor(C/65536)/255*a
local G=math.floor(C/256)%%256/255*a
local B=C%%256/255*a
local v={}
local function quad(x0,y0,x1,y1,x2,y2,x3,y3)
  table.insert(v,{x0,y0,0,R,G,B,a})
  table.insert(v,{x1,y1,0,R,G,B,a})
  table.insert(v,{x2,y2,0,R,G,B,a})
  table.insert(v,{x3,y3,0,R,G,B,a})
end
for i=1,#S do
  local P=S[i]
  local n=#P/2
  local len=0
  for k=2,n do len=len+math.sqrt((P[2*k-1]-P[2*k-3])^2+(P[2*k]-P[2*k-2])^2) end
  local t=math.min(1,math.max(0,(obj.time-(i-1)*D*0.4)/D))
  t=1-(1-t)^3
  local rest=len*t
  local cut=0
  if HEAD>0 then cut=HEAD*0.8 end
  local walked=0
  for k=2,n do
    local x0,y0,x1,y1=P[2*k-3],P[2*k-2],P[2*k-1],P[2*k]
    local l=math.sqrt((x1-x0)^2+(y1-y0)^2)
    if rest>0 and l>0 then
      local ux,uy=(x1-x0)/l,(y1-y0)/l
      local e=math.min(l,rest)
      local stop=e
      if rest<=l or k==n then stop=math.max(0,e-cut) end
      local px,py=-uy*W/2,ux*W/2
      local s=0
      if DASH>0 then
        s=-(walked%%(DASH*2))
        while s<stop do
          local q0,q1=math.max(0,s),math.min(stop,s+DASH)
          if q1>q0 then quad(x0+ux*q0-px,y0+uy*q0-py,x0+ux*q1-px,y0+uy*q1-py,x0+ux*q1+px,y0+uy*q1+py,x0+ux*q0+px,y0+uy*q0+py) end
          s=s+DASH*2
        end
      elseif stop>0 then
        local h=CAP
        if HEAD>0 and k==n then h=0 end
        quad(x0-ux*CAP-px,y0-uy*CAP-py,x0+ux*(stop+h)-px,y0+uy*(stop+h)-py,x0+ux*(stop+h)+px,y0+uy*(stop+h)+py,x0-ux*CAP+px,y0-uy*CAP+py)
      end
      if HEAD>0 and (rest<=l or k==n) and rest>1 then
        local x,y=x0+ux*e,y0+uy*e
        local w=HEAD*0.45
        quad(x,y,x-ux*HEAD-uy*w,y-uy*HEAD+ux*w,x-ux*HEAD*0.8,y-uy*HEAD*0.8,x-ux*HEAD+uy*w,y-uy*HEAD-ux*w)
      end
    end
    rest=rest-l
    walked=walked+l
  end
end
obj.setoption("antialias",1)
if #v>0 then obj.drawpoly(v) end"""


@dataclass
class Style:
    """色と書体。参考に寄せた既定値（ベージュの地に、明朝の濃い灰色。強調は赤と青）。"""
    back: str = "efeadb"
    ink: str = "56524c"
    pale: str = "a8a296"
    colors: dict = field(default_factory=lambda: {"赤": "e4555a", "青": "2391c2"})
    font: str = "Noto Serif JP SemiBold"

    def color(self, name: str | None) -> str:
        if not name:
            return self.ink
        return {"薄": self.pale, **self.colors}.get(name, name)


@dataclass
class Item:
    """オブジェクト 1 つ。effects は (エフェクトの名前, 項目) の並び。"""
    start: int
    end: int
    effects: list[tuple[str, dict]]
    keys: list[int] = field(default_factory=list)   # 中間点のコマ
    layer: int | None = None
    name: str = ""


def curve(points: list[tuple[float, float]], per: int = 14) -> list[tuple[float, float]]:
    """点をなめらかにつないだ折れ線（Catmull-Rom）。"""
    if len(points) < 3:
        return points
    def beyond(a, b):   # 端の点を折り返して延ばす（端の傾きが寝て、折れて見えないように）
        return 2 * a[0] - b[0], 2 * a[1] - b[1]
    p = [beyond(points[0], points[1]), *points, beyond(points[-1], points[-2])]
    out = [points[0]]
    for i in range(1, len(p) - 2):
        a, b, c, d = p[i - 1:i + 3]
        for k in range(1, per + 1):
            t = k / per
            out.append(tuple(0.5 * (2 * b[j] + (c[j] - a[j]) * t + (2 * a[j] - 5 * b[j] + 4 * c[j] - d[j]) * t * t
                                    + (3 * b[j] - a[j] - 3 * c[j] + d[j]) * t ** 3) for j in (0, 1)))
    return out


def text(style: Style, s: str, x: float, y: float, size: float, start: int, end: int, color: str | None = None,
         align: str = "中央揃え[中]", fade: float = FADE_IN, edge: bool = False) -> Item:
    """文字。「*…*」は赤、「_…_」は青。edge は縁取り（地図や写真の上で読めるように）。"""
    out, tone = "", None
    for ch in s:
        if ch in "*_" and (tone is None or tone == ch):
            tone = None if tone else ch
            out += f"<#{style.color({'*': '赤', '_': '青'}[ch])}>" if tone else "<#>"
        else:
            out += ch
    return Item(start, end, [
        ("テキスト", {"サイズ": f"{size:.2f}", "字間": "0.00", "行間": "0.00", "表示速度": "0.00", "フォント": style.font,
                      "文字色": style.color(color), "影・縁色": "000000", "文字装飾": "縁取り文字" if edge else "標準文字", "文字揃え": align, "B": "0", "I": "0",
                      "テキスト": encode_text(out), "文字毎に個別オブジェクト": "0", "自動スクロール": "0", "移動座標上に表示": "0",
                      "オブジェクトの長さを自動調節": "0"}),
        ("標準描画", {**DRAW, "X": f"{x:.2f}", "Y": f"{y:.2f}"}),
        ("フェード", {"イン": f"{fade:.2f}", "アウト": f"{FADE_OUT:.2f}"})])


def lines(style: Style, polylines: list[list[tuple[float, float]]], start: int, end: int, color: str | None = None,
          width: float = 3, sec: float = 0.6, head: float = 0, dash: float = 0, cap: float | None = None) -> Item:
    """頭から伸びる線。head は矢印の先の長さ、dash は点線の長さ、cap は両端のはみ出し（省けば太さの半分。棒グラフは 0）。"""
    body = ",".join("{" + ",".join(f"{v:.1f}" for p in pl for v in p) + "}" for pl in polylines)
    lua = LINE_LUA % {"lines": body, "width": width, "color": style.color(color), "sec": sec, "head": head, "dash": dash,
                      "out": FADE_OUT, "cap": width / 2 if cap is None else cap}
    return Item(start, end, [
        ("図形", {"図形の種類": "四角形", "サイズ": "1", "縦横比": "0.00", "ライン幅": "4000", "色": "ffffff", "角を丸くする": "0"}),
        ("標準描画", dict(DRAW)), ("スクリプト制御", {"スクリプト": encode_text(lua)})])


def box(style: Style, x: float, y: float, w: float, h: float, start: int, end: int, color: str | None = "薄", width: float = 2) -> Item:
    a, b, c, d = (x - w / 2, y - h / 2), (x + w / 2, y - h / 2), (x + w / 2, y + h / 2), (x - w / 2, y + h / 2)
    return lines(style, [[a, b, c, d, a]], start, end, color, width, 0.5)


def dot(style: Style, x: float, y: float, r: float, start: int, end: int, color: str | None = None) -> Item:
    return Item(start, end, [
        ("図形", {"図形の種類": "円", "サイズ": f"{r * 2:g}", "縦横比": "0.00", "ライン幅": "4000", "色": style.color(color), "角を丸くする": "0"}),
        ("標準描画", {**DRAW, "X": f"{x:.2f}", "Y": f"{y:.2f}"}),
        ("フェード", {"イン": "0.20", "アウト": f"{FADE_OUT:.2f}"})])


def image(path, x: float, y: float, zoom: float, start: int, end: int, fade: float = 0) -> Item:
    return Item(start, end, [
        ("画像ファイル", {"ファイル": str(path), "表示番号": "0,0,再生範囲,0", "再生速度": "100.00", "ループ再生": "0", "連番ファイル": "0"}),
        ("標準描画", {**DRAW, "X": f"{x:.2f}", "Y": f"{y:.2f}", "拡大率": f"{zoom:.3f}"}),
        ("フェード", {"イン": f"{fade:.2f}", "アウト": "0.00"})])


def view(moves: list[tuple[int, int, float, float, float]], start: int, end: int, layers: int,
         first: tuple[float, float, float] = (0.0, 0.0, 100.0)) -> Item:
    """視点。moves は (始めのコマ, 終わりのコマ, 中心にする x, y, 拡大率)。始めは first（省けば全体）。なめらかに動かすため、
    動く間は 2 コマごとに中間点を打つ（AviUtl2 の標準の動き方には加減速が無い）。"""
    keys, now = [(start, *first)], first
    for a, b, x, y, z in moves:
        n = max(1, (b - a) // 2)
        for k in range(n + 1):
            t = k / n
            e = t * t * t * (t * (6 * t - 15) + 10)
            keys.append((round(a + (b - a) * t), *(p + (q - p) * e for p, q in zip(now, (x, y, z)))))
        now = (x, y, z)
    keys.append((end, *now))
    uniq: list = []
    for k in keys:
        if uniq and k[0] <= uniq[-1][0]:
            uniq[-1] = (uniq[-1][0], *k[1:])
        else:
            uniq.append(k)

    def track(f) -> str:
        v = [f(k) for k in uniq]
        return f"{v[0]:.3f}" if max(v) - min(v) < 1e-6 else ",".join(f"{q:.3f}" for q in v) + ",直線移動,0"

    return Item(start, end, [("グループ制御", {
        "X": track(lambda k: -k[1] * k[3] / 100), "Y": track(lambda k: -k[2] * k[3] / 100), "Z": "0.00", "Group": "1",
        "X軸回転": "0.00", "Y軸回転": "0.00", "Z軸回転": "0.00", "拡大率": track(lambda k: k[3]), "対象レイヤー数": str(layers)})],
        keys=[k[0] for k in uniq[1:-1]], name="視点")


def angle(p: tuple[float, float], q: tuple[float, float]) -> float:
    return math.atan2(q[1] - p[1], q[0] - p[0])
