# aviutl-ryousan

AviUtl ExEdit2（AviUtl2）で手で仕上げた親の `.aup2` から、台詞と声を差し替えてショートを量産する Claude Code プラグイン `aviutl-ryousan` と、それを配るマーケットプレイスを兼ねたリポジトリ。YMM4 版（`ymm4-ryousan`）の AviUtl2 版として作り直している。

## 今の状態

**setup（点検）まで。まだ量産はできない。**

| 段 | 中身 | 状態 |
|---|---|---|
| C0 | 調査: `.aup2` の書式、親のどのオブジェクトを台詞として扱うかの約束、mp4 の書き出し方法、AquesTalk の呼び方と規約（[docs/調査_C0.md](docs/調査_C0.md)） | 済 |
| C1 | 骨組み: プラグインの設定、setup の点検 | 済 |
| C2 | 声: 声のソフトの抽象（VOICEVOX 互換・ゆっくり・ほか）、キャラごとの切り替え | 未 |
| C3 | 組み立て: `.aup2` の読み書き、台詞の差し替えと時刻の追従 | 未 |
| C4 | 親の登録: AviUtl2 で手で作った親をフォーマットとして登録する | 未 |
| C5 | 書き出し: mp4 への書き出しと検査 | 未 |
| C6 | スキル: ryousan・setup・export・title・upload | 未 |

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
- **Python 3.12**（3.10 以上。部品は要らない。決定 P9）
- 素材は入っていない。親 `.aup2`・効果音・BGM・画像は素材パックで別に配る。

## 入れ方

まだ使える段ではない（上の表）。使えるようになったら、Claude Code で次のように入れる。

```
/plugin install aviutl-ryousan --marketplace Ragazzo249/aviutl-ryousan
```

## 使い方

Claude Code に話しかけて使う。

- 「setup して」: 設定・AviUtl2・AviUtl2 MCP・ffmpeg を点検して、表で見せる。

## ライセンス

未定（決定 P6）。
