# CHANGELOG

## 0.2.0（2026-12-18）

- キャラごとの声の切り替え（決定 P10〜P12）: VOICEVOX 互換（VOICEVOX・AivisSpeech）・ゆっくり（AquesTalkPlayer）・任意のコマンド。パックの `pack.json` と作業フォルダの `voices.json` で決め、`python -m src.voices` で一覧と試しの読み上げ。
- 点検に、声のソフトが使えるか・AquesTalk のプリセット・クレジットの行を足す。
- 設定に `aquestalk_player_exe`（任意）を足す。

## 0.1.0（2026-12-18）

- setup スキルと点検（`python -m src.doctor`）: 設定・素材パック・AviUtl ExEdit2 の本体と版・AviUtl2 MCP のサーバーとブリッジ・ffmpeg・ffprobe（決定 P9）。
- 書き出しは AviUtl2 MCP を前提にする（決定 P8）。

## 0.0.1（2026-12-18）

- 骨組み: マーケットプレイス、プラグインの設定（作業フォルダ・素材パック・AviUtl2 の本体）、作業規約、決定 P1〜P6。
