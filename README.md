# aviutl-ryousan

AviUtl ExEdit2（AviUtl2）で手で仕上げた親の `.aup2` から、台詞と声を差し替えてショートを量産する Claude Code プラグイン `aviutl-ryousan` と、それを配るマーケットプレイスを兼ねたリポジトリ。YMM4 版（`ymm4-ryousan`）の AviUtl2 版として作り直している。

## 今の状態

**親をフォーマットに登録し、台本から声を作って組み直し、mp4 に書き出し、タイトル案を出して YouTube に予約投稿するまでを、量産のスキルで通せる。タイトル案と量産の冒頭で再生数を分析し、タイトルと小ネタの決まりを自動で直す。チャンネルの聞き取りで目的と事実の出どころを決め、量産の台本の事実を出どころと照らす。小ネタの題材と画像を Minecraft Wiki から替え、告知の枠をチャンネルの告知の中身で埋める。量産の元になる参考ショートを探し、Gemini に編集の質を判定させて候補を出す。BGM はまだ（段 C6d-2）。**

| 段 | 中身 | 状態 |
|---|---|---|
| C0 | 調査: `.aup2` の書式、親のどのオブジェクトを台詞として扱うかの約束、mp4 の書き出し方法、AquesTalk の呼び方と規約（[docs/調査_C0.md](docs/調査_C0.md)） | 済 |
| C1 | 骨組み: プラグインの設定、setup の点検 | 済 |
| C2 | 声: 声のソフトの抽象（VOICEVOX 互換・ゆっくり・ほか）、キャラごとの切り替え | 済 |
| C3 | 組み立て: `.aup2` の読み書き、台詞の差し替えと時刻の追従 | 済 |
| C4 | 親の登録（フォーマット）と、量産のスキル（決定 P21〜P23） | 済 |
| C5 | 書き出し: mp4 への書き出しと検査 | 済 |
| C6a | タイトル案と投稿（YMM4 版から写した。決定 P18〜P20） | 済 |
| C6b | 再生数の分析と、タイトル・小ネタの決まりの自動の調整（決定 P24） | 済 |
| C6c-1 | チャンネルの聞き取りと、台本の事実の出どころの検査（決定 P25） | 済 |
| C6c-2 | 小ネタ（題材・画像）・告知の枠・Minecraft の効果音（決定 P26） | 済 |
| C6d-1 | 参考ショート探し（決定 P27） | 済 |
| C6d-2 | BGM（参考の BGM の特定・フリー BGM の登録と差し替え・音量の合わせ） | 未 |

## YMM4 版との違い

- **声を先に作る。** 行ごとに声のソフトで wav を作り、実際の長さで親を組み直す。YMM4 版にあった「YMM4 で開いて保存 → 2 回目の書き出し」は要らない。
- **声のソフトを選べる。** キャラごとに VOICEVOX 互換（VOICEVOX・COEIROINK・AivisSpeech）、ゆっくり（AquesTalk）、ほかのソフトを切り替える。
- **親は新しく作る。** YMM4 版の親 `.ymmp` は移さない。

## 前提

- **Windows**
- **AviUtl ExEdit2**（2.1.18a で確認）
- **AviUtl2 MCP**（gomi1124/Aviutl2MCP。1.0.0 で確認）。mp4 の書き出しに使う（決定 P8）。このプラグインには入っていないので、各自で入れる
- **ffmpeg・ffprobe**（`winget install Gyan.FFmpeg`）
- 声のソフト（どれか 1 つ。VOICEVOX など）
- **Python 3.12**（3.10 以上）。setup が `${CLAUDE_PLUGIN_DATA}/venv` に venv を作り、yt-dlp を入れる（決定 P20）
- 素材は入っていない。親 `.aup2`・効果音・BGM・画像は素材パックで別に配る。

## 入れ方

まだ使える段ではない（上の表）。使えるようになったら、Claude Code で次のように入れる。

```
/plugin install aviutl-ryousan --marketplace Ragazzo249/aviutl-ryousan
```

## 使い方

Claude Code に話しかけて使う。

- 「setup して」: 設定・キャラの声と声のソフト・AviUtl2・AviUtl2 MCP・ffmpeg を点検して、表で見せる。
- 「<呼び名> で 1 本作って」: 登録したフォーマットから 1 本作り、投稿までを通す（ryousan スキル）。
- 「この親を量産用にしたい」: 手で仕上げた親をフォーマットとして登録する（format-register スキル）。
- 「mp4 に書き出して」: 組み直した `.aup2` を mp4 にして検査する（export スキル）。
- 「タイトル案」: 投稿先のチャンネルで伸びたショートのタイトルを取り、5 案と推奨を出す（title スキル）。
- 「タイトル案」「1 本作って」の冒頭: 投稿先のチャンネルの再生数を分析し、タイトルと小ネタの決まりを自動で直して知らせる（毎日の記録は setup がタスクスケジューラに登録する）。ブランドの方針（変えてはいけない言い方）は、パックの `pack.json` の `brand` に書く。
- 「聞き取りをして」: チャンネルごとに 1 回だけ、目的・分野・見る人・事実の出どころ・映さないものなどを決めて、素材パックに書く（channel スキル）。聞き取りの済んだパックでは、量産の台本の事実ごとに出どころと引用を書き（`<台本>.claims.json`）、組み立ての前にエンジンが照らす。brand・domain・formats_of の無い今までのパックは、聞き取りは要らない。
- 小ネタ: フォーマットに小ネタの区間（`trivia`）があれば、量産で題材と画像を替えられる。題材は使用済み・定番として外した事実を避け、「定番でない理由」を台本に書く。画像は Minecraft Wiki から取ってパックに出典つきで置く（`python -m src.wiki_image`）。題材ファイルと当て方（`<フォーマット>.fill.json`）があれば、題材ファイルから埋める。
- 告知: チャンネルのパックの `pack.json` に告知の中身（`promo`）があり、当て方に告知の枠（`promo`）があれば、告知の台詞とロゴ・札・音・動画を差し替える。
- Minecraft の効果音: 親に置くなら `python -m src.mc_sounds` で作業フォルダに取り出す（setup スキル）。パックには写さず、親は `${MC_SOUNDS}` で指す。
- 「投稿して」: 投稿の設定に従って YouTube に予約投稿する。説明欄には素材とキャラの声のクレジットが入る（upload スキル）。投稿先は素材パックの `pack.json` の `channel.youtube_channel_id`。

### 親の作り方（決定 P13）

AviUtl ExEdit2 で親を仕上げたら、レイヤーに名前を付けて保存する（レイヤーの名前の欄をダブルクリック）。

| レイヤー | 名前 | 置くもの |
|---|---|---|
| 声 | `声:<キャラ>`（例: `声:れいむ`） | 台詞ごとの声の wav（音声ファイル）。キャラは「キャラの声の決め方」の名前 |
| 字幕 | `字幕` か `字幕:<何でも>`（例: `字幕:ツッコミ`） | 台詞の字幕（テキスト）。声と同じフレームで始める |

- 声 1 つが台詞 1 行。声どうしは重ねない。
- 字幕の無い台詞があってもよい。台詞と組にならない字幕（画面の飾りの文など）は、文を変えずに時刻だけ動く。

### 親を登録する（決定 P21・P22）

「この親を量産用にしたい」で format-register スキルが流す。親の作りを確かめ（`python -m src.format_register check`）、作業フォルダに下書きとして登録して試し（`draft`）、了承のあとパックに上げる（`promote`）。パックに上げると、親とパックの外の素材がパックに写り、素材のパスが `${PACK}` で書き直され、素材の出典を尋ねて目録（`assets.json`）に書く。登録した親を直すときは、展開した写し（`materialize`）を AviUtl2 で直して登録し直す。

### 台本から組み立てる（決定 P14・P15・P21）

「<フォーマットの呼び名> で 1 本作って」で ryousan スキルが、台本づくり → 組み立て → 書き出し → タイトル案 → 投稿までを流す。手で動かすなら:

1. `python -m src.lines --format <名前>`（登録していない親なら `python -m src.lines <親>.aup2`）で親の台詞の一覧を見る。
2. 台本（JSON）を書く。行は親の台詞と同じ数・同じ順。フォーマットで固定の行は `null`。

```json
{
  "format": "intro",
  "name": "intro_001",
  "lines": [
    { "text": "すごいサーバーを\n見つけました", "read": "すごいサーバーをみつけました" },
    { "text": "なんだなんだ" }
  ]
}
```

3. `python -m src.build <台本>.json` で、行ごとの声を作り、作業フォルダの `out/<名前>.aup2` に組み直す。声の長さに合わせて後ろの台詞・字幕・背景・効果音をずらし、長い字幕は画面の幅に収まるよう縮める。

### mp4 に書き出す（決定 P16・P17）

`python -m src.export <組み直した>.aup2` で、書き出し専用の AviUtl2 を起動し、AviUtl2 MCP で全フレームを描いて mp4 にする（出力先は組み直したときの `out/<名前>.mp4`）。利用者が開いている AviUtl2 には触らない。音声は `.aup2` から ffmpeg で混ぜる。書き出したあと、大きさ・フレーム数・長さ・音声・無音でないかを検査する。

- 「書き出し」と言えば export スキルが流す。
- 音声で扱えるのは、音声ファイル・音声付きの動画・グループ制御(音声) の音量と左右だけ。動く音量・音声のフィルタ・ループ・再生速度の変更が親にあれば、書き出す前に止める。
- 描画は AviUtl2 のプレビューの描画を使う。37 秒のショートで 2 分ほどかかる。

### キャラの声の決め方（決定 P10〜P12）

パックの `pack.json` にキャラごとの声を書く。パックを使う人は同じ声になる。

```json
{
  "name": "demo",
  "characters": {
    "れいむ": { "voice": { "engine": "aquestalk", "preset": "れいむ" } },
    "ずんだもん": { "voice": { "engine": "voicevox", "speaker": 3, "speed": 1.1 }, "credit": "VOICEVOX:ずんだもん" }
  }
}
```

この PC だけ声を替えたいときは、作業フォルダの `voices.json` に書く（パックより優先）。

```json
{
  "engines": {
    "voicevox": { "url": "http://127.0.0.1:50021" },
    "mytts": { "type": "command", "command": ["C:/tools/tts.exe", "--text", "{text}", "--out", "{out}"] }
  },
  "characters": {
    "れいむ": { "voice": { "engine": "voicevox", "speaker": 2 }, "credit": "VOICEVOX:四国めたん" }
  }
}
```

| 声のソフト | 書く項目 |
|---|---|
| `voicevox`・`aivisspeech`（VOICEVOX 互換の HTTP） | `speaker`（必須。スタイルの ID）、`speed`・`pitch`・`intonation`・`volume`・`pre`・`post`（任意） |
| `aquestalk`（AquesTalkPlayer） | `preset`（必須。AquesTalkPlayer のプリセット名）。設定の `aquestalk_player_exe` に AquesTalkPlayer.exe の場所を入れる |
| `command`（`voices.json` で足したもの） | コマンドの雛形の `{名前}` に入れる値。`{text}`（読み上げる文）と `{out}`（出力の wav）は自動で入る |

- 確かめ方: `python -m src.voices list`（キャラと声のソフトの一覧）、`python -m src.voices say <キャラ> <文>`（試しに作る）、`python -m src.voices speakers`（VOICEVOX の ID の一覧）、`python -m src.voices presets`（AquesTalkPlayer のプリセットの一覧）。
- **ゆっくり（AquesTalk）**: 個人の非営利は無償。収益化・団体での利用には、アクエストの「使用ライセンス（商用コンテンツ向け）」が要る。

## 開発

テストは pytest で流す（`plugins/aviutl-ryousan/engine` で `python -m pytest tests`。pytest は `requirements-dev.txt`）。YMM4 版から写したモジュールのコメントの「YMM4 版 P…」は、YMM4 版のリポジトリの決定の番号。

## ライセンス

未定（決定 P6）。
