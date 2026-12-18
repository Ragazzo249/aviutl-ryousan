---
name: setup
description: aviutl-ryousan（AviUtl ExEdit2 のショート量産）の初期設定と点検。Python の確認、設定（作業フォルダ・素材パックのフォルダ・AquesTalkPlayer の場所）、素材パック、キャラの声と声のソフト（VOICEVOX・AivisSpeech・AquesTalkPlayer など）、AviUtl ExEdit2 の本体、AviUtl2 MCP（サーバーとブリッジ）、ffmpeg・ffprobe を確かめ、結果を表で見せる。「setup して」「初期設定」「点検して」「量産が動かない」で使う。
---

# setup（初期設定と点検）

初めて使うとき・何かが動かないときに流す。何度流してもよい。Claude は 1〜4 を順に行い、5 の形で報告する。

## 決まり（Claude 向け）

- コマンドは **PowerShell ツール**で流す。最後の `"rc=$LASTEXITCODE"` で終了コードを読む。
- プラグインのフォルダ（`${CLAUDE_PLUGIN_ROOT}`）には何も書かない。エンジンを呼ぶときは `PYTHONDONTWRITEBYTECODE=1` を付ける。
- エンジンは Python の標準ライブラリだけで動く（決定 P9）。venv は作らない。
- 利用者はプログラミングに詳しくないことがある。「何が足りないか」「何をすればよいか」を日本語で短く伝える。

## 1. 設定を確かめる

| 項目 | 値 |
|---|---|
| 作業フォルダ（workspace_dir） | `${user_config.workspace_dir}` |
| 素材パックのフォルダ（packs_dir） | `${user_config.packs_dir}` |
| AviUtl ExEdit2 の本体（aviutl2_exe、任意） | `${user_config.aviutl2_exe}` |
| AquesTalkPlayer の本体（aquestalk_player_exe、任意） | `${user_config.aquestalk_player_exe}` |

値が `${user_config.<項目名>}` の形のままのものは未設定。2〜4 は続けてよい（3 の表で NG になる）。報告で次を案内する:

> 設定がまだ入っていません。`/plugin` を開いて aviutl-ryousan を選び、作業フォルダと素材パックのフォルダを入れてください。入れたら Claude Code を開き直して、もう一度「setup して」と言ってください。

- 作業フォルダ: 台本・声・出力を置く自分のフォルダ。素材パックのフォルダと同じ・パックの中にはしない。
- 素材パックのフォルダ: `pack.json` を持つパックを入れたフォルダ（パックの 1 つ上）。
- AviUtl ExEdit2 の本体は普通は空でよい（`C:\Program Files\AviUtl2\aviutl2.exe` などを探す）。3 の表で見つからないときだけ入れる。
- AquesTalkPlayer の本体は、ゆっくりの声（`aquestalk`）を使うキャラがいるときだけ要る。

## 2. Python を確かめる

次を順に試し、最初に 3.10 以上が出たものを使う（以後「PC の Python」。`py -3.12` がダメなら `python` に置き換える）。

```powershell
py -3.12 --version; "rc=$LASTEXITCODE"
```
```powershell
python --version; "rc=$LASTEXITCODE"
```

どちらも失敗する・3.10 より古いときは止めて案内する: 「Python 3.12 を入れてください（`winget install Python.Python.3.12`、または python.org の Windows installer で *Add python.exe to PATH* に印を付ける）。入れたら Claude Code を開き直して、もう一度 setup してください。」

## 3. 点検を流す

```powershell
$env:CLAUDE_PLUGIN_OPTION_WORKSPACE_DIR = "${user_config.workspace_dir}"; $env:CLAUDE_PLUGIN_OPTION_PACKS_DIR = "${user_config.packs_dir}"; $env:CLAUDE_PLUGIN_OPTION_AVIUTL2_EXE = "${user_config.aviutl2_exe}"; $env:CLAUDE_PLUGIN_OPTION_AQUESTALK_PLAYER_EXE = "${user_config.aquestalk_player_exe}"; $env:PYTHONDONTWRITEBYTECODE = "1"
Push-Location "${CLAUDE_PLUGIN_ROOT}/engine"; try { py -3.12 -m src.doctor } finally { Pop-Location }; "rc=$LASTEXITCODE"
```

出力は `| 項目 | 結果 | 中身 | 直し方 |` の表と `NG n 件・注意 m 件`。`rc=1` は NG があるという意味（点検は最後まで済んでいる）。

- 「声のソフト（voicevox）」などが NG で「つながりません」なら、そのソフト（VOICEVOX・AivisSpeech）を起動してもらってから 3 を流し直す。量産のたびに起動しておく必要がある。
- 「キャラの声」が NG なら、中身のメッセージに従って `pack.json` か作業フォルダの `voices.json` を直す。書き方は README の「キャラの声の決め方」。
- 「声の決まったキャラがいない」は注意。パックを受け取るか、`voices.json` に書くまで量産できない。
- 声を確かめたいと言われたら、同じ環境変数のまま `py -3.12 -m src.voices list`（一覧）・`py -3.12 -m src.voices say <キャラ> <文>`（試しに作った wav の場所と長さを出す）を流す。

## 4. AviUtl2 MCP を確かめる（必須。決定 P8）

mp4 の書き出しと試写は AviUtl2 MCP（gomi1124/Aviutl2MCP）を使う。**このプラグインには入っていない**（各自で入れる）。

- 3 の表の「AviUtl2 MCP のサーバー」「AviUtl2 MCP のブリッジ」が NG なら、配布元の手順で入れてもらう。入れたら AviUtl2 を起動し直す。
- 表が OK でも、Claude Code に登録されていないと Claude が使えない。この session で `mcp__aviutl2__aviutl_get_status` が使えるかを見る。使えなければ、配布元の手順にある `claude mcp add` で登録してもらい、Claude Code を開き直してもらう。
- AviUtl2 が起動していれば `mcp__aviutl2__aviutl_get_status` で `connectionState` を見る。起動していないのは NG ではない（量産のときに起動する）。

## 5. 報告

1. 3 の表をそのまま見せる（4 の結果の行を足す）。
2. NG と注意について、やること（直し方）を番号つきで短く書く。
3. すべて OK なら「量産の準備ができました」と伝える。
