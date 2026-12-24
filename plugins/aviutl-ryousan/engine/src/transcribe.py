"""参考ショートの声を faster-whisper で文字にする（語ごとの時刻つき。YMM4 版 P305 の写し。決定 P37）。

使い方: python -m src.transcribe <音声か動画> [-o 出力の json]

- モデルは large-v3、GPU（CUDA）があれば float16、無ければ CPU の int8。GPU で失敗したら CPU でやり直す。
- モデルは ${CLAUDE_PLUGIN_DATA}/whisper に置く（無ければ Hugging Face の既定のキャッシュ）。初回は約 3 GB を落とす。
- 前の文の続きとして読ませない（condition_on_previous_text=False）ので、同じ入力なら同じ結果。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .errors import RyousanError
from .console import utf8_console

MODEL = "large-v3"
REPO_ID = "Systran/faster-whisper-large-v3"
MODEL_GB = 3.0
SR = 16000
LANGUAGE = "ja"
DATA_ENV = "CLAUDE_PLUGIN_DATA"
SETUP_GUIDE = "「setup して」と頼むと venv に faster-whisper が入ります（入れたら Claude Code を開き直す）"
# 声の無い所で曲の歌詞やお決まりの文を作ってしまう区間を落とす。no_speech だけで決めない: ゆっくりの声に BGM が重なると、
# 正しく聞き取れた文（avg_logprob −0.08）でも no_speech が 0.91 になり、54 秒の動画の後ろ半分が抜けた
NO_SPEECH = 0.6
UNSURE_LOGPROB = -0.5
# 文の頭の合わせ直し（snap_heads）: 声の帯の大きさが、前後 RISE_SEC 秒で一番立ち上がる所。語の終わりの HEAD_BEFORE_END 秒前から
# 離れるほど、1 秒につき HEAD_PULL dB だけ不利にする。正解の分かる動画で、頭のずれの中央値が 0.25 秒から 0.02 秒になった
VOICE_BAND = (200, 4000)
RISE_SEC = 0.05
HEAD_BEFORE_END = 0.1
HEAD_PULL = 40.0


class Missing(RyousanError):
    pass


def need() -> None:
    if importlib.util.find_spec("faster_whisper") is None:
        raise Missing(f"faster-whisper が入っていないので文字起こしができません。{SETUP_GUIDE}")


def model_root() -> Path | None:
    d = os.environ.get(DATA_ENV, "").strip()
    return Path(d) / "whisper" if d else None


def cached(root: Path | None = None) -> bool:
    root = root if root is not None else model_root()
    if root is None:
        try:
            from huggingface_hub import constants
        except ImportError:
            return False
        root = Path(constants.HF_HUB_CACHE)
    snap = root / f"models--{REPO_ID.replace('/', '--')}" / "snapshots"
    return any((s / "model.bin").is_file() for s in snap.glob("*")) if snap.is_dir() else False


def decode(src: Path):
    import numpy as np
    p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", str(SR),
                        "-f", "f32le", "-"], capture_output=True, stdin=subprocess.DEVNULL)
    if p.returncode:
        err = p.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RyousanError(f"音声を読めません: {src}（ffmpeg: {(err or [''])[-1][-200:]}）")
    return np.frombuffer(p.stdout, dtype=np.float32)


def _devices() -> list[tuple[str, str]]:
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0:
            return [("cuda", "float16"), ("cpu", "int8")]
    except (ImportError, RuntimeError):
        pass
    return [("cpu", "int8")]


def _run(audio, device: str, compute: str, root: Path | None) -> list:
    from faster_whisper import WhisperModel
    model = WhisperModel(MODEL, device=device, compute_type=compute, cpu_threads=min(os.cpu_count() or 4, 8),
                         download_root=str(root) if root else None)
    segs, _ = model.transcribe(audio, language=LANGUAGE, word_timestamps=True, vad_filter=False, beam_size=5,
                               condition_on_previous_text=False)
    return list(segs)


def not_speech(s) -> bool:
    return s.no_speech_prob >= NO_SPEECH and s.avg_logprob < UNSURE_LOGPROB


def snap_heads(audio, words: list[dict], segments: list[dict]) -> None:
    """文の頭の語の始まりを、声が鳴り始めた所に直す（words と segments を書き換える）。Whisper は文の頭の語を、前の語の
    終わりから始まるとみなすことが多く、間の無音まで含めてしまう。"""
    import numpy as np
    hop, win = SR // 200, SR // 40
    n = (len(audio) - win) // hop
    if n <= 0:
        return
    f = np.fft.rfftfreq(win, 1 / SR)
    band = (f >= VOICE_BAND[0]) & (f < VOICE_BAND[1])
    k = round(RISE_SEC * SR / hop)

    def at(t: float) -> int:
        return int(round((t * SR - win / 2) / hop))

    for s in segments:
        w = next((w for w in words if abs(w["start"] - s["start"]) < 0.011), None)
        if w is None:
            continue
        a, b = max(0, at(w["start"] - RISE_SEC) - k), min(n, at(w["end"] + RISE_SEC) + k)
        if b - a <= 2 * k:
            continue
        idx = np.arange(win)[None, :] + hop * np.arange(a, b)[:, None]
        e = 10 * np.log10((np.abs(np.fft.rfft(audio[idx] * np.hanning(win), axis=1)) ** 2)[:, band].sum(1) + 1e-7)
        best = max(range(k, len(e) - k), key=lambda i: e[i:i + k].mean() - e[i - k:i].mean()
                   - HEAD_PULL * abs(((a + i) * hop + win / 2) / SR - (w["end"] - HEAD_BEFORE_END)))
        t = round(min(((a + best) * hop + win / 2) / SR, w["end"]), 3)
        w["start"] = s["start"] = t


def transcribe(src: Path, out=print) -> dict:
    """{"model", "device", "sec", "words": [{word, start, end}], "segments": [{start, end, text}],
    "dropped": [声ではないとみて落とした {start, end, text}]}。"""
    need()
    audio = decode(src)
    res = {"model": MODEL, "device": None, "sec": 0.0, "words": [], "segments": [], "dropped": []}
    if not len(audio) or float(abs(audio).max()) < 1e-6:
        res["note"] = "音声が無い（無音）"
        return res
    root = model_root()
    if root:
        root.mkdir(parents=True, exist_ok=True)
    if not cached(root):
        out(f"文字起こしのモデル（faster-whisper {MODEL}、約 {MODEL_GB:g} GB）を初めて落とします。数分かかります"
            f"（置き場所: {root or 'Hugging Face の既定のキャッシュ'}）")
    t0 = time.time()
    last = None
    for device, compute in _devices():
        try:
            segs = _run(audio, device, compute, root)
            res["device"] = f"{device}・{compute}"
            break
        except RuntimeError as e:   # CUDA の部品が足りない PC では、読み込みか最初の推論で落ちる
            last = e
    else:
        raise RyousanError(f"文字起こしに失敗しました（{last}）")
    for s in segs:
        row = {"start": round(float(s.start), 3), "end": round(float(s.end), 3), "text": s.text.strip()}
        if not_speech(s):
            res["dropped"].append(row)
            continue
        res["segments"].append(row)
        for w in s.words or []:
            res["words"].append({"word": w.word.strip(), "start": round(float(w.start), 3), "end": round(float(w.end), 3)})
    snap_heads(audio, res["words"], res["segments"])
    res["sec"] = round(time.time() - t0, 1)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="参考の声を faster-whisper で文字にする（語ごとの時刻つき）")
    ap.add_argument("src", help="音声か動画")
    ap.add_argument("-o", "--out", help="出力の json（省くと表だけ出す）")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        r = transcribe(Path(a.src), out=lambda s: print(s, flush=True))
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    if a.out:
        Path(a.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    for s in r["segments"]:
        print(f"{s['start']:6.2f}-{s['end']:6.2f} {s['text']}")
    print(f"{len(r['segments'])} 文・{len(r['words'])} 語（{r['model']}・{r['device']}・{r['sec']} 秒）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
