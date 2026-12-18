# CHANGELOG

## 0.5.0（2026-12-18）

- タイトル案（title スキル）と YouTube への予約投稿・認証・予約の変更・投稿後の mp4 の片づけ（upload スキル）を YMM4 版から写した（決定 P18・P19）。クレジットは `.aup2` の素材とキャラの声から読む。
- setup が venv を作り、yt-dlp を入れる（決定 P20）。点検に yt-dlp と投稿の設定・認証の行を足した。
- 素材パックの `pack.json` を YMM4 版と同じ形にそろえた。

## 0.4.0（2026-12-18）

- mp4 への書き出しと検査（`python -m src.export`、export スキル、決定 P16・P17）: 書き出し専用の AviUtl2 を起動し、MCP で全フレームを描いて ffmpeg で mp4 にする。音声は `.aup2` から混ぜる。
- 組み直した `.aup2` は、開いたときに組み直したシーンが表に出る。

## 0.3.0（2026-12-18）

- 台本から親の `.aup2` を組み直す（`python -m src.build`、決定 P13〜P15）: 行ごとの声を作り、字幕を差し替え、声の長さに合わせて後ろをずらす。長い字幕は幅に収める。
- 親の台詞の一覧（`python -m src.lines`）。

## 0.2.0（2026-12-18）

- キャラごとの声の切り替え（決定 P10〜P12）: VOICEVOX 互換（VOICEVOX・AivisSpeech）・ゆっくり（AquesTalkPlayer）・任意のコマンド。パックの `pack.json` と作業フォルダの `voices.json` で決め、`python -m src.voices` で一覧と試しの読み上げ。
- 点検に、声のソフトが使えるか・AquesTalk のプリセット・クレジットの行を足す。
- 設定に `aquestalk_player_exe`（任意）を足す。

## 0.1.0（2026-12-18）

- setup スキルと点検（`python -m src.doctor`）: 設定・素材パック・AviUtl ExEdit2 の本体と版・AviUtl2 MCP のサーバーとブリッジ・ffmpeg・ffprobe（決定 P9）。
- 書き出しは AviUtl2 MCP を前提にする（決定 P8）。

## 0.0.1（2026-12-18）

- 骨組み: マーケットプレイス、プラグインの設定（作業フォルダ・素材パック・AviUtl2 の本体）、作業規約、決定 P1〜P6。
