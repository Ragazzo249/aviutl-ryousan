---
name: export
description: 組み直した AviUtl ExEdit2 の .aup2 を mp4 に書き出して検査する。書き出し専用の AviUtl2 を起動し、AviUtl2 MCP で全フレームを描いて ffmpeg で mp4 にし、音声は .aup2 から混ぜる。大きさ・フレーム数・長さ・音声・無音でないかを検査し、代表のコマを目で確かめる。「mp4 に書き出して」「動画にして」「書き出した mp4 を確かめて」で使う。
---

# export（mp4 に書き出して検査する）

## 決まり（Claude 向け）

- コマンドは **PowerShell ツール**で流す。`PYTHONDONTWRITEBYTECODE=1` を付ける。Python は setup が作った venv（`${CLAUDE_PLUGIN_DATA}/venv`）のもの。
- 書き出しは、こちらが起動した AviUtl2 だけを使う。利用者が開いている AviUtl2 は閉じない・触らない。
- 書き出しには数分かかる（54 秒・60 fps のショートで 5 分ほど、17 分・30 fps の解説動画で 1 時間を超えることがある）。始める前に、時間がかかることと、**書き出し用の AviUtl2 が最大 3 つ開くが閉じないでほしい**ことを一言伝える。
- 2 分で時間切れになるので、必ず `run_in_background: true` で流し、終わりの知らせを待つ（待つ間に同じコマンドを流し直さない）。

## 1. 書き出す

```powershell
$env:CLAUDE_PLUGIN_OPTION_WORKSPACE_DIR = "${user_config.workspace_dir}"; $env:CLAUDE_PLUGIN_OPTION_PACKS_DIR = "${user_config.packs_dir}"; $env:CLAUDE_PLUGIN_OPTION_AVIUTL2_EXE = "${user_config.aviutl2_exe}"; $env:CLAUDE_PLUGIN_DATA = "${CLAUDE_PLUGIN_DATA}"; $env:PYTHONDONTWRITEBYTECODE = "1"
Push-Location "${CLAUDE_PLUGIN_ROOT}/engine"; try { & "${CLAUDE_PLUGIN_DATA}/venv/Scripts/python.exe" -m src.export "<組み直した .aup2>" } finally { Pop-Location }; "rc=$LASTEXITCODE"
```

- 進み具合（`音声を混ぜた`・`AviUtl2 を 3 つ開いた`・`9%`…）は標準エラーに出る。最後に検査の表が出る。
- 書き出した mp4 は、作業フォルダの `_out/書き出しの記録.jsonl` に記録される（投稿のあとの片づけが、プラグインの書き出した mp4 を見分けるのに使う）。
- 出力先は、組み直したときに決めた `out/<名前>.mp4`。別の場所にするなら `-o <出力.mp4>`。
- 同時に開く AviUtl2 の数は、PC の空きに合わせて 1〜3 で決まる（決定 P35）。書き出し中にほかの作業が重いと言われたら `--workers 1` を付ける（時間は 1.6 倍ほどになる）。
- 描けた所は作業フォルダの `_out/書き出しの途中` に残る（決定 P50）。途中で止まったら、AviUtl2 が閉じているのを確かめて**同じコマンドをもう 1 度流す**と、続きから描く。`.aup2` か素材が変わると最初からになる。
- `rc=0`: 検査がすべて OK。`rc=1`: エラーか、検査に NG がある。

## 2. よくあるエラー

| エラー | 直し方 |
|---|---|
| 「〜が動く値です」「ループ再生です」「〜が付いています」など（音声） | 親の音声の設定が、書き出しでまだ扱えない（決定 P16）。親を直すか、利用者に伝えて止める |
| 「素材が見つかりません」 | 親が参照する音声ファイルが無い。素材パックを受け取り直すか、親のパスを直す |
| 「MCP でつながりません」 | AviUtl2 MCP のブリッジが入っていない・古い。setup の点検を流す |
| 「大きさが〜です」 | MCP の描画が縮められている。AviUtl2 MCP の版を確かめる |

## 3. 目で確かめる

検査が OK でも、絵は目で見る。3 秒ごとのコマを 1 枚に並べ、Read ツールで見る:

```powershell
ffmpeg -v error -y -i "<mp4>" -vf "fps=1/3,scale=180:-1,tile=7x3" -frames:v 1 "<作業フォルダ>/_out/sheet.png"; "rc=$LASTEXITCODE"
```

字幕のはみ出し・重なり、黒い画面（背景の素材が無い）が無いかを見る。音は聞けないので、**利用者に mp4 を再生して聞いてもらう**（声の読み間違い・音量のつり合い）。

## 4. 報告

1. mp4 の場所と長さ。
2. 検査の表。
3. 目で見て気づいたこと。
4. 「再生して、声と音量を確かめてください」と頼む。
5. 投稿の設定が「投稿しない」でなければ、続けて upload スキルで投稿する（量産の終わりから来たとき）。
