---
name: ryousan
description: 登録したフォーマット（手で仕上げた AviUtl ExEdit2 の親 .aup2）から、台詞を差し替えたショートを量産する。フォーマットを選ぶ → 台本づくり（題材を聞き、行ごとの字幕と読みを表で確かめる）→ 行ごとの声を作って親を組み直す → mp4 に書き出して検査する → タイトル案（5 案＋推奨）→ 投稿の設定に従って YouTube に投稿、までを通す。「<フォーマットの呼び名> で 1 本作って」「台本から作って」「量産して」で使う。
---

# ryousan（フォーマットから 1 本作る）

登録したフォーマットの親を、台詞だけ差し替えて 1 本にする（決定 P21）。親の行の数と並びはそのまま。フォーマットがまだ無ければ format-register スキルを案内する。

## 決まり（Claude 向け）

- コマンドは **PowerShell ツール**で流し、`"rc=$LASTEXITCODE"` で終了コードを読む。Python は setup が作った venv のもの。
- 台本は作業フォルダの `scripts/<名前>.json` に **Write ツール**で書く。`<名前>` は `<フォーマット名>_<今日の日付>_<題材の短い英数字>`（例: `raid_20261218_pvp`）。出力は作業フォルダの `out/<名前>.aup2`・`out/<名前>.mp4`。
- 声のソフト（VOICEVOX など）は、組み立ての前に起動しておいてもらう。つながらないと 3 で止まる。
- 書き出しは、こちらが起動した AviUtl2 だけを使う。利用者が開いている AviUtl2 には触らない。

## エンジンの呼び方

```powershell
$env:CLAUDE_PLUGIN_OPTION_WORKSPACE_DIR = "${user_config.workspace_dir}"; $env:CLAUDE_PLUGIN_OPTION_PACKS_DIR = "${user_config.packs_dir}"; $env:CLAUDE_PLUGIN_OPTION_AVIUTL2_EXE = "${user_config.aviutl2_exe}"; $env:CLAUDE_PLUGIN_OPTION_AQUESTALK_PLAYER_EXE = "${user_config.aquestalk_player_exe}"; $env:CLAUDE_PLUGIN_DATA = "${CLAUDE_PLUGIN_DATA}"; $env:PYTHONDONTWRITEBYTECODE = "1"
Push-Location "${CLAUDE_PLUGIN_ROOT}/engine"; try { & "${CLAUDE_PLUGIN_DATA}/venv/Scripts/python.exe" <エンジン> } finally { Pop-Location }; "rc=$LASTEXITCODE"
```

設定が `${user_config.<項目名>}` の形のまま・venv が無いときは setup を案内する。

## 1. フォーマットを選ぶ

```
<エンジン> = -m src.format_register list
```

利用者の言った呼び名を、表の「名前」か「別名」に当てる。当たらない・複数に当たるときは、表を見せて AskUserQuestion で選んでもらう。登録済み（置き場所が「パック …」）を使う。「下書き」は登録の途中なので、利用者が名前で言ったときだけ使う。

## 2. 台本を書く

1. 親の台詞を見る: `<エンジン> = -m src.lines --format <名前>`。行ごとのキャラ・字幕・役割（`固定` はフォーマットで変えない行）が出る。
2. 題材を聞く（言われていなければ）。パックの決まりの文書や約束があれば従う。
3. 行ごとに字幕（`text`。改行は `\n`）と読み（`read`。読み間違えやすい語はかなで。省けば字幕を読む）を決め、**表で見せて確かめてもらう**。親の字幕の長さに近づける（長いと自動で縮むが、読みにくくなる）。
4. 台本を書く:

   ```json
   {"format": "<名前>", "name": "<名前>_20261218_pvp",
    "lines": [null, {"text": "Java版とBE版に\n対応したサーバー", "read": "ジャバばんとビーイーばんにたいおうしたサーバー"}, …]}
   ```

   行の数・並びは 1 の表と同じ。`固定` の行は `null`（親の文のまま）。字幕が 2 つ以上の行は `"captions": ["…", "…"]` で全部書く。

## 3. 組み立てる

```
<エンジン> = -m src.build "${user_config.workspace_dir}/scripts/<名前>.json"
```

- `rc=0`: 行ごとの声の秒と、長さの変化が出る。`注意:` の行（字幕を縮めた・フォーマットの上限を超えた・組にならない字幕）を利用者に伝える。上限を超えたら、台詞を短くして 2 からやり直すかを尋ねる。
- `rc=1`: 出力をそのまま伝える。よくあるもの: 声のソフトにつながらない（起動してもらう）・台本の行の数が違う・固定の行を変えた・キャラの声が決まっていない（setup の「キャラの声」）。

## 4. mp4 に書き出して検査する

export スキルの手順で `${user_config.workspace_dir}/out/<名前>.aup2` を書き出す（数分かかると先に伝える）。検査が OK でも、コマを並べて目で見て、利用者に再生して聞いてもらう。

## 5. タイトル案

title スキルの手順で出す。台本の `lines` と題材を材料にする。フォーマットがパックのものなら `--pack <パック名>` を付ける（投稿先と同じチャンネルの参考を取るため）。

## 6. 投稿する

upload スキルの手順で `${user_config.workspace_dir}/out/<名前>.mp4` を投稿する（投稿の設定が「投稿しない」なら飛ばす）。投稿先が決まらないときは、1 のフォーマットのパックを `--pack` で付ける。

## 7. 報告

1. できたもの: `out/<名前>.mp4` の場所と長さ、書き出しの検査の結果。
2. 3 の注意、4 で目で見て気づいたこと、聞いて確かめてほしいこと。
3. タイトルの推奨と、投稿の結果（URL・公開の時刻。dry-run ならそう書く）。
