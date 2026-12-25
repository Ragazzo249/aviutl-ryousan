---
name: setup
description: aviutl-ryousan（AviUtl ExEdit2 のショート量産）の初期設定と点検。再生数を毎日記録するタスク（タスクスケジューラ）の登録と点検、Python の確認、venv の作成（yt-dlp は毎回最新に上げる）、設定（作業フォルダ・素材パックのフォルダ・AquesTalkPlayer の場所）、素材パック、キャラの声と声のソフト（VOICEVOX・AivisSpeech・AquesTalkPlayer など）、AviUtl ExEdit2 の本体、AviUtl2 MCP（サーバーとブリッジ）、ffmpeg・ffprobe・yt-dlp を確かめ、YouTube への投稿の設定（投稿先・公開範囲・タイトルなどの決め方・予約の時刻）と認証を行い、結果を表で見せる。「setup して」「初期設定」「点検して」「量産が動かない」「投稿の設定を変えて」「YouTube の認証」「再生数の記録」で使う。
---

# setup（初期設定と点検）

初めて使うとき・何かが動かないときに流す。何度流してもよい。Claude は 1〜6 を順に行い、7 の形で報告する。「投稿の設定を変えて」「YouTube の認証」と言われたときは 5 だけを行い、4 の点検を流して 7 で報告する。

## 決まり（Claude 向け）

- コマンドは **PowerShell ツール**で流す。最後の `"rc=$LASTEXITCODE"` で終了コードを読む。
- プラグインのフォルダ（`${CLAUDE_PLUGIN_ROOT}`）には何も書かない。エンジンを呼ぶときは `PYTHONDONTWRITEBYTECODE=1` を付ける。
- エンジンは `${CLAUDE_PLUGIN_DATA}/venv`（プラグインを更新しても消えない場所）の Python で流す（決定 P20）。プラグインのフォルダには venv を作らない。
- **OAuth のクライアント・トークンのファイルは開かない・見せない。**
- 利用者はプログラミングに詳しくないことがある。「何が足りないか」「何をすればよいか」を日本語で短く伝える。

## 1. 設定を確かめる

| 項目 | 値 |
|---|---|
| 作業フォルダ（workspace_dir） | `${user_config.workspace_dir}` |
| 素材パックのフォルダ（packs_dir） | `${user_config.packs_dir}` |
| AviUtl ExEdit2 の本体（aviutl2_exe、任意） | `${user_config.aviutl2_exe}` |
| AquesTalkPlayer の本体（aquestalk_player_exe、任意） | `${user_config.aquestalk_player_exe}` |

値が `${user_config.<項目名>}` の形のままのものは未設定。2〜4 は続けてよい（4 の表で NG になる）。報告で次を案内する:

> 設定がまだ入っていません。`/plugin` を開いて aviutl-ryousan を選び、作業フォルダと素材パックのフォルダを入れてください。入れたら Claude Code を開き直して、もう一度「setup して」と言ってください。

- 作業フォルダ: 台本・声・出力を置く自分のフォルダ。素材パックのフォルダと同じ・パックの中にはしない。
- 素材パックのフォルダ: `pack.json` を持つパックを入れたフォルダ（パックの 1 つ上）。
- AviUtl ExEdit2 の本体は普通は空でよい（`C:\Program Files\AviUtl2\aviutl2.exe` などを探す）。4 の表で見つからないときだけ入れる。
- AquesTalkPlayer の本体は、ゆっくりの声（`aquestalk`）を使うキャラがいるときだけ要る。

## 2. Python を確かめる

次を順に試し、最初に 3.11 以上が出たものを使う（以後「PC の Python」。`py -3.12` がダメなら `python` に置き換える）。

```powershell
py -3.12 --version; "rc=$LASTEXITCODE"
```
```powershell
python --version; "rc=$LASTEXITCODE"
```

どちらも失敗する・3.11 より古いときは止めて案内する: 「Python 3.12 を入れてください（`winget install Python.Python.3.12`、または python.org の Windows installer で *Add python.exe to PATH* に印を付ける）。入れたら Claude Code を開き直して、もう一度 setup してください。」

## 3. venv を作り、依存を入れる

PC の Python で（`py -3.12` がダメなら `python` に置き換える）:

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"; py -3.12 "${CLAUDE_PLUGIN_ROOT}/scripts/bootstrap.py" --data "${CLAUDE_PLUGIN_DATA}"; "rc=$LASTEXITCODE"
```

- `rc=0`: 出力の `OK: venv は既にある` / `作った` / `入れ直した` を報告に使う。
- yt-dlp（タイトル案で使う）も同じ venv に入れ、流すたびに最新に上げる。`注意: yt-dlp を入れられませんでした`（`rc=0` のまま）なら、タイトル案だけ使えない。ネットにつながってから、もう一度 setup してもらう。
- `rc=1`: `NG:` の行をそのまま見せて止める（ネットにつながらない・プロキシなど）。

## 4. 点検を流す

以後、エンジンはこの形で呼ぶ（`<エンジン>` を替える）:

```powershell
$env:CLAUDE_PLUGIN_OPTION_WORKSPACE_DIR = "${user_config.workspace_dir}"; $env:CLAUDE_PLUGIN_OPTION_PACKS_DIR = "${user_config.packs_dir}"; $env:CLAUDE_PLUGIN_OPTION_AVIUTL2_EXE = "${user_config.aviutl2_exe}"; $env:CLAUDE_PLUGIN_OPTION_AQUESTALK_PLAYER_EXE = "${user_config.aquestalk_player_exe}"; $env:CLAUDE_PLUGIN_DATA = "${CLAUDE_PLUGIN_DATA}"; $env:PYTHONDONTWRITEBYTECODE = "1"
Push-Location "${CLAUDE_PLUGIN_ROOT}/engine"; try { & "${CLAUDE_PLUGIN_DATA}/venv/Scripts/python.exe" <エンジン> } finally { Pop-Location }; "rc=$LASTEXITCODE"
```

点検は `<エンジン> = -m src.doctor`。

出力は `| 項目 | 結果 | 中身 | 直し方 |` の表と `NG n 件・注意 m 件`。`rc=1` は NG があるという意味（点検は最後まで済んでいる）。

- 「声のソフト（voicevox）」などが NG で「つながりません」なら、そのソフト（VOICEVOX・AivisSpeech）を起動してもらってから 4 を流し直す。量産のたびに起動しておく必要がある。
- 「キャラの声」が NG なら、中身のメッセージに従って `pack.json` か作業フォルダの `voices.json` を直す。書き方は README の「キャラの声の決め方」。
- 「声の決まったキャラがいない」は注意。パックを受け取るか、`voices.json` に書くまで量産できない。
- 「指紋照合（shazamio。任意。参考の BGM の特定）」は 3 の venv に入る。注意でも量産はできる（bgm スキルが、ページの曲名表示だけで探す）。
- 「参考の測り」（任意）は 3 の venv に入る。注意でも量産はできる。文字起こしのモデル（約 3 GB）は、初めて参考を測るときに落とす。
- 「フリー BGM」が注意なら、パックの親が使う曲の音源が手元に無い。直し方の配布ページから利用者に落としてもらい、書いてある `register` で入れる（音源は規約でパックに入れられない）。
- 声を確かめたいと言われたら、`<エンジン> = -m src.voices list`（一覧）・`-m src.voices say <キャラ> <文>`（試しに作った wav の場所と長さを出す）を流す。

### 4-1. AviUtl2 MCP を確かめる（必須。決定 P8）

mp4 の書き出しと試写は AviUtl2 MCP（gomi1124/Aviutl2MCP）を使う。**このプラグインには入っていない**（各自で入れる）。

- 4 の表の「AviUtl2 MCP のサーバー」「AviUtl2 MCP のブリッジ」が NG なら、配布元の手順で入れてもらう。入れたら AviUtl2 を起動し直す。
- 4 の表が OK でも、Claude Code に登録されていないと Claude が使えない。この session で `mcp__aviutl2__aviutl_get_status` が使えるかを見る。使えなければ、配布元の手順にある `claude mcp add` で登録してもらい、Claude Code を開き直してもらう。
- AviUtl2 が起動していれば `mcp__aviutl2__aviutl_get_status` で `connectionState` を見る。起動していないのは NG ではない（量産のときに起動する）。

### 4-2. Minecraft の効果音を取り出す（4 の表に「Minecraft の効果音」の行があるとき。決定 P26）

パックの親が Minecraft の効果音（`${MC_SOUNDS}\…`）を使うと、4 の表に「Minecraft の効果音」の行が出る。注意なら、各自の PC で取り出す（Mojang の音なので、パックでは配らない）:

1. Minecraft Java 版をランチャーで一度起動してあることを確かめる（ゲームのファイルが `%APPDATA%\.minecraft\assets` にできる。別の場所に入れているなら、その `.minecraft` の場所を聞く）。
2. `<エンジン> = -m src.mc_sounds`（別の場所なら `--minecraft "<.minecraft の場所>"`）。作業フォルダの `minecraft_sounds/` に、音楽とレコードを除く効果音を写してカタログを作る。2 回目からは変わった分だけ写す。
3. 親を作るときに音を探すなら `<エンジン> = -m src.mc_sounds find <語>`（例: `ゾンビ`）。説明・長さ・ファイルの場所が出る。そのファイルを AviUtl2 で親に置けば、登録で `${MC_SOUNDS}` に書き直る。

### 4-3. 手持ちの BGM のフォルダ（任意。利用者が言ったときと、初めての setup のとき。決定 P29）

「手持ちの BGM のフォルダを登録して」と言われたときは、ここだけを行い、4 を流して報告する。値は作業フォルダの `この PC の設定.json` に書く（JSON は利用者に書かせない）。無くても量産できる。

1. `<エンジン> = -m src.config show` で今の値を見る。
2. AskUserQuestion「自分で集めた BGM のフォルダはありますか（量産の BGM の候補にします。パックには写しません）」。選択肢「無い（推奨）」「ある」。ある → フォルダを答えてもらい（複数は `;` 区切り）、**中の曲を投稿する動画に入れてよいと利用者が決めたか**を確かめてから書く: `-m src.config set "bgm_dirs=<フォルダ>"`。
3. BGM の大きさの好みを言われたら `-m src.config set bgm_gap_db=<dB>`（声より何 dB 小さくするか。既定 10。大きいほど BGM が小さい）。

### 4-4. 手持ちの効果音のフォルダ（任意。利用者が言ったときと、参考を測る前。決定 P38）

参考ショートを測るとき（`-m src.copy_ref`）、効果音がどの素材かを波形で照らす。照らす素材は、パックの効果音・取り出した Minecraft の音・このフォルダの音。多いほど、効果音の有無と種類が分かる。

- フォルダを答えてもらい（複数は `;` 区切り。下のフォルダも見る）、`-m src.config set "se_dirs=<フォルダ>"` で書く。照らすだけで、音は写さない・送らない。

### 4-5. 素材の API の鍵（任意。利用者が言ったときと、写真・映像を探す前。決定 P43）

4 の表の「素材の API の鍵」が注意でも量産はできる（鍵の要らないサービスは使える）。入れるときは stock スキルの「1. 鍵を入れる」に従う。**鍵の値はチャットに貼らせない・鍵のファイルは読まない。**

## 5. YouTube への投稿の設定と認証

量産の最後に、完成したショートを YouTube に投稿する（upload スキル）。ここでは投稿の決め方を設定し、認証を済ませる。エンジンの呼び方は 4 のコマンドの `-m src.doctor` を替えたもの。**OAuth のクライアント・トークンのファイルは開かない・見せない。**

### 5-1. 投稿の決め方

```
<エンジン> = -m src.upload settings
```

今の設定（無ければ既定）が出る。**設定のファイルがまだ無い（出力に「まだ無いので既定」）か、利用者が変えたいと言ったときだけ**、AskUserQuestion で 4 問まとめて尋ねる（setup を流し直すたびには尋ねない）:

| 問い | 選択肢（先頭が既定） | 設定 |
|---|---|---|
| 完成したショートをどこに投稿しますか | YouTube ショート（推奨）／投稿しない | `destination=youtube`・`none` |
| 公開範囲は | 予約公開（推奨。非公開で上げ、指定の時刻に自動で公開）／非公開／即時公開 | `privacy=scheduled`・`private`・`public` |
| タイトル・説明欄・タグは | 自動（推奨。タイトル案の推奨とパックのクレジット）／投稿前に確認／手入力 | `metadata=auto`・`confirm`・`manual` |
| 予約公開の時刻は | 毎日 18:00 の空いている枠（推奨）／毎日 18:00（同じ時刻に重なってもよい）／Other に時刻（`12:00,18:00` のように複数可） | `schedule_rule=next_free`・`fixed`、`schedule_times=18:00` |

続けて、もう 1 回の AskUserQuestion で次を尋ねる（YMM4 版 P380）:

| 問い | 選択肢（先頭が既定） | 設定 |
|---|---|---|
| 投稿が済んだ mp4 はどうしますか（1 本 50〜200 MB。`.aup2` は残るので、あとで書き出し直せる） | 残す（推奨）／消す（プラグインが量産して書き出し、上げ終わったものだけ。ごみ箱に入れず完全に消す） | `mp4_after_upload=keep`・`delete` |

答えを `<項目>=<値>` に直して書く（例）:

```
<エンジン> = -m src.upload settings destination=youtube privacy=scheduled metadata=auto schedule_rule=next_free schedule_times=18:00
```

- 「空いている枠」は、毎日の時刻のうち、投稿先のチャンネルで YouTube に予約中の動画（最近の 50 本）と、手元の投稿の記録のうち同じチャンネルの予約が使っていない一番早い枠。ほかのチャンネルの予約は枠を埋めない。今から `lead_minutes`（既定 30 分）より近い枠は使わない。
- **認証済みのチャンネルが 2 つ以上のときだけ**（4 の表の「YouTube の認証」が「認証済みのチャンネル 2 個」以上。5-2 で 2 つ目を認証したときも、そのあとにここへ戻る）、上の 4 問に続けて AskUserQuestion で次を尋ねる（1 回に 4 問まで。チャンネルが多ければ分ける）。1 つなら尋ねない（上の 4 問だけ）。チャンネルの名前と ID は `settings` の出力の「チャンネルごと」の行（「<名前>」（UC…））から取る（YMM4 版 P364・P367）。

  | 問い | 選択肢（先頭が既定） | 設定 |
  |---|---|---|
  | <チャンネル名> の予約公開の時刻は？（1 日に出す本数ぶん）（チャンネルごとに 1 問） | ほかのチャンネルと同じ（推奨。上の予約公開の時刻）／毎日 18:00／10:00 と 18:00／Other に時刻（`10:00,15:00,18:00` のように複数可） | 同じ: `channels.<UC…>.schedule_times=`（チャンネルの値を外す）。ほか: `channels.<UC…>.schedule_times=<時刻>` と `channels.<UC…>.label=<チャンネル名>` |
  | 同じ動画（同じ mp4）を <A> と <B> の両方に上げてよいですか（1 問） | 毎回確かめる（推奨。2 つ目のチャンネルに上げるとき `--again` が要る）／上げてよい／上げない（チャンネルごとに別の動画を作る） | `cross_post=ask`・`allow`・`forbid` |

  例: `<エンジン> = -m src.upload settings "channels.UCxxxxxxxxxxxxxxxxxxxxxx.schedule_times=10:00,15:00,18:00" "channels.UCxxxxxxxxxxxxxxxxxxxxxx.label=最強連盟" cross_post=ask`。書いたら出力の「チャンネルごと」の行を見せて確かめてもらう（チャンネルの値の無い項目には「（共通）」が付く）。
  - `cross_post` は、別のチャンネルに上げた記録のある mp4 の扱い。同じチャンネルに同じ mp4 を上げ直すのは、どの値でも `--again` が要る（今までどおり）。`forbid` は別のチャンネルの記録があれば `--again` でも止める。
- **投稿が済んだ mp4**（`mp4_after_upload`）: 「消す」にすると、投稿のたびに、前の分も含めて上げ終わった mp4 を確かめて消す（消す条件は upload スキルの 6）。利用者が自分で書き出した・編集した・持ち込んだ mp4 は消さない。認証済みのチャンネルが 2 つ以上で `cross_post` が `ask`・`allow` だと、もう 1 つのチャンネルに上げるか「もう上げない」と答えるまで残る（`settings` の出力に `注意:` が出る）。同じ動画を 2 つのチャンネルに上げない運用なら `cross_post=forbid` を合わせて勧める。「ディスクの空きが足りない」「投稿した mp4 を消すようにして」と言われたときも、ここだけを尋ねて書く。
- **投稿先のチャンネル**（`channel`。言われたときだけ変える）: 既定は空で、動画が素材を使うパックの `pack.json` の `channel.youtube_channel_id` に上げる。この PC ではパックのチャンネルではなく別のチャンネル（自分のチャンネルなど）に上げると言われたら、そのチャンネルの URL か ID を尋ねて `channel=<答え>` で書く（どのパックの動画もそこに上がる。パックの channel はタイトル案の参考にそのまま使う）。パックに戻すときは `channel=`。書いたら 5-2 でそのチャンネルの認証を確かめる（YMM4 版 P191・P192）。
- 利用者が JSON を書くことはない。値は問いで聞いて `settings <項目>=<値>` で書く（チャンネルごとの値は `channels.<UC…>.<項目>=<値>`。書ける項目は `schedule_times`・`schedule_rule`・`cross_post`・`label`。空の値で外すと上の共通の値に戻る）。
- ほかの項目（言われたときだけ変える）: `category_id`（既定 22。ゲームは 20）、`tags`（既定のタグ。`,` 区切り）、`description_head`（説明欄の頭に入れる文。改行は `\n` と書く。例: `"description_head=【Discordはこちら】\nhttps://…"`）、`made_for_kids`（既定 false）、`notify_subscribers`（既定 true）、`daily_upload_limit`（1 日の投稿の上限。既定 100）、`audited`（5-3）。
- **横の解説動画の投稿**（`explain.<項目>`。解説動画を投稿したいと言われたときだけ尋ねる。決定 P55）: ショートとは別に決める。投稿先のチャンネルの URL か ID を尋ねて `explain.channel=<答え>` で書く（書くまで解説動画は投稿されない。素材パックのチャンネルには自動で上げない）。ショートが「投稿しない」なら `explain.destination=youtube` も書く。ほかに変えられるのは `explain.privacy`（書かなければショートと同じ）・`explain.metadata`（既定 `confirm`）・`explain.category_id`（既定 27 = 教育）・`explain.tags`・`explain.description_head`。空の値で外す。予約の時刻はチャンネルごとの枠（`channels.<UC…>.schedule_times`）で変える。書いたら 5-2 でそのチャンネルを認証する。15 分を超える動画は、チャンネルの電話番号の確認（https://www.youtube.com/verify）も要る。
- 投稿しない（`destination=none` で、`explain.destination` も無いか `none`）なら 5-2・5-3 は飛ばす。

### 5-2. 認証（4 の表の「YouTube の認証」「投稿先のチャンネル（<パック> か 投稿の設定）」）

認証は**チャンネルごと**に保存する。チャンネルを増やしても前の認証は残り、切り替えで認証し直すことはない。投稿先は投稿の設定の `channel`（5-1）があればそれで、「投稿先のチャンネル（投稿の設定）」の行に 1 つだけ出る。無ければパックの `pack.json` の `channel.youtube_channel_id` で決まり、「投稿先のチャンネル（<パック>）」の行にパックごとに出る。どちらの行も、そのチャンネルの認証の有無を見る（下の「<パック>」の案内は「投稿の設定」の行にも当てはめる）。

- **「YouTube の認証」が OK**: 切れていないかを確かめる（認証済みのチャンネルごとに 1 回問い合わせる）。`<エンジン> = -m src.upload check`。`rc=0` なら済み。`rc=2` なら出力の「認証し直す・認証するチャンネル」を、下の「認証する」で 1 つずつ認証する。
- **「投稿先のチャンネル（<パック>）」が注意で「の認証が無い」**: そのチャンネル（中身の `UC…` か `@…`）を下の「認証する」で認証する。
- **「投稿先のチャンネル（<パック>）」が「channel.youtube_channel_id が無い」**: そのパックの動画は投稿の前に止まる（投稿先を推測しない）。投稿に使うパックなら、投稿先のチャンネルの URL を利用者に尋ね、パックの `pack.json` の `channel.youtube_channel_id` に書くよう案内する（pack スキルでパックを返す）。素材だけのパックなら（中身が「—」）そのままでよい。
- 中身に「どのチャンネルのものかが記録されていません」とあれば、前の版で保存した認証が残っている。`check` を流すと問い合わせて分ける（認証し直さなくてよい）。
- **「OAuth クライアントがまだ無い」**: 利用者に Google Cloud で OAuth クライアントを作ってもらう（自分の Google アカウントで、無料）。次の手順を見せる:
  1. https://console.cloud.google.com/ でプロジェクトを作る（名前は何でもよい）。
  2. 「API とサービス」→「ライブラリ」で **YouTube Data API v3** を有効にする。続けて **YouTube Analytics API** も有効にする（再生数の分析で、過去の動画の日ごとの再生数と維持率を読む。無くても投稿と分析はできる。YMM4 版 P92）。
  3. 「OAuth 同意画面」（Google Auth Platform）: 対象は「外部」、アプリ名と連絡先のメールを入れる（ロゴは入れない。入れると Google の審査が要る）。**公開ステータスは「テスト」のままにする**（「アプリを公開」は押さない）。「対象」の**テストユーザーに、投稿先のチャンネルを管理している Google アカウントを足す**（ブランドアカウントのチャンネルなら、そのチャンネルを管理している個人の Google アカウント）。足していないと、許可の画面で「<アプリ名> は Google の審査プロセスを完了していません。このアプリは現在テスト中で、デベロッパーに承認されたテスターのみがアクセスできます」と出て止まる。そう出たら、選んだアカウントをテストユーザーに足してから認証し直す。
     - 「テスト」のままだと、認証は **7 日で切れる**（そのたびに下の「認証する」で認証し直す。下の「7 日で切れたとき」）。
     - 「本番環境」にしたいと言われたら: 「アプリを公開」を押すと「ブランディング ページで構成を完了する必要があります」と出て、youtube.upload は機密性の高いスコープなので、ブランディングに**ホームページとプライバシーポリシーの公開 URL が要る**。Google の審査に回ることもある。URL を用意できる人だけにし、既定はテストのままにする。
  4. 「認証情報」→「認証情報を作成」→「OAuth クライアント ID」→ 種類「**デスクトップ アプリ**」→ 作ったら JSON をダウンロードする。
  5. JSON のファイルの場所を Claude に伝える（リポジトリ・共有フォルダ・素材パックには置かない）。
- **認証する**（「未認証」・`check` が `rc=2`）: 「ブラウザで Google の許可の画面が開きます。投稿先のチャンネルのアカウントを選んで、すべての項目を許可してください（予約の時刻を変えるため、動画の編集・削除の項目も出ます。プラグインが使うのは予約の時刻の変更だけです）。『このアプリは Google で確認されていません』と出たら『詳細』→『（アプリ名）に移動』で進みます」と伝えてから流す（タイムアウト 600000。利用者が許可するまで最大 5 分待つ）:

  ```
  <エンジン> = -m src.upload auth --client "<JSON のパス>"
  ```

  2 回目からは `--client` は要らない（保存してある）。認証するチャンネルが決まっているときは、流す前に「<チャンネル> のアカウント（ブランドアカウントならそのチャンネル）を選んでください」と伝える。`rc=0` で「認証しました: チャンネル「…」」と、認証済みのチャンネルの一覧・パックごとの投稿先の認証の有無が出る。「まだ認証の無い投稿先」が出たら、そのチャンネルのアカウントを選んでもらってもう一度流す（違うチャンネルを認証しても前の認証は消えない。同じチャンネルなら置き換わる）。`rc=2` は出力の案内（許可されなかった項目・時間切れ・デスクトップ アプリでない）をそのまま伝える。
- **「YouTube Analytics API（任意）」が注意のとき**: 中身が「許可が無い」なら、上の「認証する」でそのチャンネルを認証し直す（許可の画面で YouTube Analytics の項目にも印を付ける。0.8.0 までの認証には無い）。中身が「有効になっていない」なら、Google Cloud の「API とサービス」→「ライブラリ」で YouTube Analytics API を有効にしてもらう（GCP の操作は利用者が行う。Claude は設定を変えない）。どちらも急がない: 無いあいだも、再生数の分析は yt-dlp（毎日の記録）と Data API だけで動く。`auth` の出力に「YouTube Analytics の許可（yt-analytics.readonly）がありません」と出たら、同じ案内をする。
- **「予約の変更の許可」が注意のとき**: 中身の認証は、予約を変える許可（`youtube.force-ssl`）を足す前のもの。投稿と再生数の分析はそのまま動くが、予約の時刻の変更（upload スキルの 5）ができない。上の「認証する」でそのチャンネルを認証し直す（許可の画面ですべての項目に印を付ける。チャンネルが複数なら 1 つずつ。同じチャンネルの認証が置き換わる）。`check` の出力の「予約を変える許可（youtube.force-ssl）の無い認証」も同じ。`auth` が「許可されなかった項目があります（youtube.force-ssl）」で `rc=2` なら、印を付け忘れているので、もう一度流してすべてに印を付けてもらう（YMM4 版 P261）。
- **7 日で切れたとき**（OAuth 同意画面が「テスト」のとき）: 4 の表の「YouTube の認証」はネットに出ないので OK のまま（認証した日時が出る。7 日たっていたら切れている）。`check` が「認証が使えません: チャンネル…: 認証が切れているか、取り消されています（invalid_grant）」と `rc=2`「認証し直す・認証するチャンネル: UC…」を出す（投稿でも同じ文で `rc=2`）。出力の後ろに「テストのままなら、7 日ごとに『setup して』で認証し直してください」と出るので、そのとおりそのチャンネルを下の「認証する」で認証し直す（`--client` は要らない。同じチャンネルの認証が置き換わり、そこから 7 日使える）。
- 保存先は `${CLAUDE_PLUGIN_DATA}/youtube/`（認証は `tokens/<チャンネル ID>.json`。プラグインを更新しても消えない、この PC の利用者の場所）。作業フォルダにもリポジトリにも置かない。

### 5-3. API プロジェクトの監査（4 の表の「API プロジェクトの監査（非公開ロック）」）

Google の監査（YouTube API Services の監査）を通っていない API プロジェクトからのアップロードは、予約公開・即時公開にしても**非公開に固定される**ことがある（2020-05-28 以降に作ったプロジェクトに課された制限。2026-11 の公式ドキュメントは「制限しない」と書いているが、古いプロジェクトや運用の変更に備えて確かめる）。

- 表が注意で「監査は分からない」なら、AskUserQuestion で 1 問: 「このプロジェクトは YouTube API の監査を通っていますか」→ `通っていない・分からない`（そのまま）／`通っている`（`audited=yes`）。
- 投稿のたびにエンジンが YouTube の応答で確かめ、非公開に変えられたら upload の結果（`rc=3`）とこの行で知らせる。そうなったら、YouTube Studio で公開範囲を手で変えてもらい、監査の申請 https://support.google.com/youtube/contact/yt_api_form を案内する。
- 「1 日の投稿の上限」: 手元の記録で数えた今日（米国太平洋時間の日付）の本数。2026-11 の公式ドキュメントでは videos.insert は別枠で 1 日 100 回（既定の `daily_upload_limit`）。Google Cloud の「割り当て」で枠が小さい（例: 1 回 1600 単位・1 日 10000 単位の古い枠なら 6 本）ときは `daily_upload_limit=6` にする。

5 で設定や認証を変えたら、4 をもう一度流して表を最新にする。

## 6. 再生数の記録を毎日動かす（タスクスケジューラ）

title・ryousan は起動のたびに再生数を分析し、タイトルと小ネタの決まりを自動で直す（YMM4 版 P89〜P99。直すのはパックの決まりを直す担当の PC だけで、ほかの PC は記録と分析だけ。YMM4 版 P282〜P284）。判定に使うエンゲージ率（タイトル）と視聴維持率（小ネタ）は YouTube Analytics API から記録のたびに少しずつ取るので、**毎日 1 回の記録**が要る（YMM4 版 P182）。ここで Windows のタスクスケジューラに 1 つだけタスク（`aviutl-ryousan-analytics-snapshot`）を登録する。タスクは Claude を呼ばず（費用はかからない）、認証の要らない yt-dlp でショートの再生数を取り、YouTube の認証が生きていれば Data API・Analytics API で補い、続けて分析（レポートを書く。決まりは書き換えない）まで行う（YMM4 版 P174）。書くのは作業フォルダの `analytics/` と `${CLAUDE_PLUGIN_DATA}` の `analytics_task.py`・`analytics_task.json` だけ。

まず状態を見る:

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"; & "${CLAUDE_PLUGIN_DATA}/venv/Scripts/python.exe" "${CLAUDE_PLUGIN_ROOT}/scripts/analytics_task.py" status --data "${CLAUDE_PLUGIN_DATA}"; "rc=$LASTEXITCODE"
```

- `rc=2`（まだ登録していない）か、出力の `config.workspace_dir`・`config.packs_dir` が 1 の設定と違う（設定を変えた）: 利用者に「再生数を毎日記録するタスクを、この PC のタスクスケジューラに 1 つ登録します（毎日 7:30。PC が止まっていたら次に起動したときに流します）」と伝えてから登録する。投稿先のチャンネルがどのパックにも無く、認証も無い（記録するチャンネルが無い）ときは登録しない。

  ```powershell
  $env:PYTHONDONTWRITEBYTECODE = "1"; & "${CLAUDE_PLUGIN_DATA}/venv/Scripts/python.exe" "${CLAUDE_PLUGIN_ROOT}/scripts/analytics_task.py" register --data "${CLAUDE_PLUGIN_DATA}" --workspace "${user_config.workspace_dir}" --packs "${user_config.packs_dir}"; "rc=$LASTEXITCODE"
  ```

  登録したら、最初の記録を 1 回流す（数秒〜1 分。同じタスクの中身を手で流す）:

  ```powershell
  $env:PYTHONDONTWRITEBYTECODE = "1"; & "${CLAUDE_PLUGIN_DATA}/venv/Scripts/python.exe" "${CLAUDE_PLUGIN_DATA}/analytics_task.py" run --data "${CLAUDE_PLUGIN_DATA}"; "rc=$LASTEXITCODE"
  ```

- `rc=0`（登録済み）: `last_result` が 0 でない・`last_log` の `rc=` が 0 でない・4 の表の「再生数の記録（毎日）」が注意なら、作業フォルダの `analytics/snapshot.log` の最後の段を読んで原因を伝える（多いのは yt-dlp の一時的な制限とネット。どちらも次の日に戻ることが多い）。プラグインを更新しても登録し直さなくてよい（タスクは版に依らない写しを呼び、流すたびに入れ済みの版を引く）。
- `rc=1`: `NG:` の行を 7 の報告に書く。量産には影響しないので止めない。
- 利用者が「記録をやめて」と言ったら: `& "${CLAUDE_PLUGIN_DATA}/venv/Scripts/python.exe" "${CLAUDE_PLUGIN_ROOT}/scripts/analytics_task.py" unregister`。

## 7. 報告

1. 4 の表をそのまま見せる（4-1 の結果の行を足す）。
2. NG と注意について、やること（直し方）を番号つきで短く書く。
3. すべて OK なら「量産の準備ができました」と伝える。
