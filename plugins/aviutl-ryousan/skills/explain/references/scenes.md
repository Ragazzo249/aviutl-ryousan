# 解説動画の台本の書式

座標は画面の真ん中が 0,0、右と下がプラス（1920×1080 なら横 -960〜960、縦 -540〜540）。

## 全体

```json
{"kind": "explain", "name": "世界の海峡", "speaker": "青山龍星", "size": [1920, 1080], "fps": 30,
 "description": "概要欄の頭の文。",
 "sources": {
   "eia": {"text": "U.S. EIA, World Oil Transit Chokepoints（2026年3月）", "url": "https://…", "kind": "一次",
           "quote": "<元の文をそのまま>", "checked": "2026-12-25"}},
 "scenes": [
   {"type": "question", "title": "なぜ 船なのか", "lines": [{"text": "なぜ船なのでしょうか。", "src": false}]},
   {"type": "bars", "title": "1日に通る石油", "source": ["eia"],
    "items": [{"text": "ホルムズ海峡", "value": 2090, "show": "2090万", "at": 1, "color": "赤"}],
    "lines": [{"text": "石油の量で比べます。", "src": false},
              {"text": "ホルムズ海峡は1日2090万バレルです。", "read": "ホルムズかいきょうは、一日2090万バレルです。", "src": "eia"}]}]}
```

- `size`・`fps` は省ける。`style` で書体（`font`）・地の色（`back`）などを替えられる。
- `src`（文の出どころ）は `sources` の id か、その並びか、`false`。
- `kind` は `一次`・`報道`・`百科事典` など。`一次` 以外は、検査で一覧に出る。

## 出す時刻（`at`）

場面の中の行で書く。`0` = 1 行目の頭、`1` = 2 行目の頭、`1.5` = 2 行目の声の半ば。省くと場面の頭。その言葉を言う所に合わせる。

## どの型にも書けるもの

| 項目 | 中身 |
|---|---|
| `title` | 上の見出し（`question` では真ん中の問い）。寄っても動かない |
| `source` | 下の出典。`["eia"]` のように id の並び（「出典: 〜」になる）か、文 |
| `headline`・`headline_at` | 真ん中の大きな文字 |
| `notes` | 好きな所の文字 `{"text", "x", "y", "at", "size", "color", "fixed"}`。`"fixed": true` は寄っても動かない |
| `rules` | 好きな所の線 `{"points": [[x,y],…], "at", "color", "width", "head", "dash"}` |
| `views` | 視点の寄り引き `{"at", "x", "y", "zoom", "sec"}`。`zoom` は %。`map` では `lon`・`lat` でも書ける |
| `from` | 始めの視点 |

色は `赤`・`青`・`薄` か 16 進（`e4555a`）。文字の中の `*…*` は赤、`_…_` は青。文字は自動で折り返さないので、長いときは `\n` で分ける。

## 型

| `type` | 使う所 | 項目（**太字**は必ず書く） |
|---|---|---|
| `question` | 問いかけ | **`title`**、`size`（72）、`at` |
| `term` | 用語・大きな数字 | **`term`**、**`def`**（説明）、`def_at`（1）、`sub`（言いかえ）、`sub_at`、`aside`（青い補い）、`aside_at`（2） |
| `relation` | 関係・流れ | **`nodes`** `{"id","text","x","y","at","size"}`、`edges` `{"from","to","text","at","color"}`、`box`（枠の [幅, 高さ]。300,110） |
| `graph` | 線のグラフ | **`curves`** `{"points","at","sec","label","label_by","color","straight","dash","dot"}`、`x_ticks`・`y_ticks`（`[[位置, "文字"],…]`）、`x_label`・`y_label`、`area`（左下の x, y, 幅, 高さ） |
| `bars` | 横の棒グラフ | **`items`** `{"text","value","show","at","color"}`、`max`、`left`（-400）、`width`（900）、`step`、`y` |
| `table` | 表 | **`columns`**、**`rows`** `{"cells","at","color"}`、`width`（1240）、`step`（84）、`size`（42）、`at` |
| `chapter` | 章の頭（概要欄の目次になる） | **`head`**、`no`（「第1章」）、`size`（76） |
| `map` | 衛星写真の地図 | 下 |
| `photo` | 写真を全画面に | **`file`**（作業フォルダからのパス）、`focus`（残したい所。写真の左上が `[0,0]`、右下が `[1,1]`。省けば真ん中） |

- `graph` の点と目盛は 0〜1（左下が 0,0）。**実際の数字のグラフは `"straight": true`**（なめらかな線は、点の間で無い値を通る）。縦の軸が 0 から始まらないときは、目盛で分かるようにする。
- `bars` の長さは 0 からの割合。
- 縦長の写真は、横の画面では上下が大きく切れる。`focus` で大事な所を残す。

### map

| 項目 | 中身 |
|---|---|
| **`bbox`** | `[西, 南, 東, 北]`（経度・緯度）。画面の比に合わせて自動で広がる。日付変更線はまたげない |
| `layer`・`date` | `day`（昼）・`night`（夜景）か、NASA GIBS のレイヤーの名前と日付 |
| `light`・`color` | 明るさ（0.62）・色の濃さ（0.55）。文字が読めるように暗くする。夜景は `light` 0.7〜0.9・`color` 1 |
| `borders`・`view` | 国境線の太さ（1.5。0 で消す）・`jpn`（日本の立場。既定）か `defacto` |
| `fills` | 国の色 `{"id": "IRN", "color", "op", "at"}`（3 文字のコード） |
| `routes` | 航路 `{"points": [[経度,緯度],…], "at", "sec", "color", "width", "head", "dash", "straight"}` |
| `points` | 地名 `{"lon","lat","text","at","by","color","size","r"}`。`by` は点から文字までのずれ（px）、`"r": 0` で点を消す |

航路はなめらかにつなぐので、岬や島の近くでは点を増やす。地名が集まる所は `by` で外へ逃がす（60 px より離すと、点と文字を線で結ぶ）。
