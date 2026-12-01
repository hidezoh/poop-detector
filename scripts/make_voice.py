"""PWA の「検出したときの音」の、ずんだもんの声を VOICEVOX で作る (web-camera/sounds/*.wav)。

VOICEVOX エンジンをこの PC の中だけで起動してから実行する。Docker なら:

    docker run --rm -d --name poopcam-voicevox -p 127.0.0.1:50021:50021 \\
        voicevox/voicevox_engine:cpu-0.26.2
    python scripts/make_voice.py
    docker stop poopcam-voicevox

Docker を使わないときは、GitHub の VOICEVOX/voicevox_engine の Releases から、OS に合う
エンジン (macOS なら voicevox_engine-macos-arm64-<版>.vvpp。中身は zip) を展開し、
`run --host 127.0.0.1 --port 50021` で起動する。2026-12-02 の音声は、0.26.2 の macOS 版で作った。

作った音声は「VOICEVOX:ずんだもん」。使うときはクレジットを表示する (NOTICE.md)。
"""

import argparse
import io
import sys
import wave
from array import array
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "web-camera" / "sounds"
# ファイル名: (文, 読み)。読みは AquesTalk 風のカナ (' のあとが下がる)。文だけだと「うん/ち」と
# 2 つに分けて読まれるので、「うんち」を 1 語 (頭が高い) として読ませる
VOICES = {
    "zundamon-unchi.wav": ("うんち！", "ウ'ンチ"),
    "zundamon-unchi-nanoda.wav": ("うんちなのだ！", "ウ'ンチナノダ"),
}
SPEAKER_NAME = "ずんだもん"
STYLE_NAME = "ノーマル"
# 知らせるための音なので、どの声も同じ大きさにそろえる (いちばん大きいところを、最大の 0.9 にする)
PEAK = 0.9


def normalize(wav_bytes: bytes, peak: float = PEAK) -> bytes:
    """16 bit の WAV の音量を、いちばん大きいところが peak になるようにそろえる。"""
    with wave.open(io.BytesIO(wav_bytes)) as src:
        params = src.getparams()
        frames = src.readframes(params.nframes)
    if params.sampwidth != 2:
        raise SystemExit(f"16 bit の WAV を想定しています ({params.sampwidth * 8} bit)")
    samples = array("h", frames)
    if sys.byteorder == "big":
        samples.byteswap()  # WAV はリトルエンディアン
    loudest = max((abs(s) for s in samples), default=0)
    if loudest:
        gain = peak * 32767 / loudest
        samples = array("h", (max(-32768, min(32767, round(s * gain))) for s in samples))
    if sys.byteorder == "big":
        samples.byteswap()
    out = io.BytesIO()
    with wave.open(out, "wb") as dst:
        dst.setparams(params)
        dst.writeframes(samples.tobytes())
    return out.getvalue()


def style_id(engine: str, session: requests.Session) -> int:
    """ずんだもん (ノーマル) の番号を、エンジンに問い合わせて決める (版で変わってもよいように)。"""
    for speaker in session.get(f"{engine}/speakers", timeout=30).json():
        if speaker["name"] == SPEAKER_NAME:
            for style in speaker["styles"]:
                if style["name"] == STYLE_NAME:
                    return int(style["id"])
    raise SystemExit(f"{SPEAKER_NAME} ({STYLE_NAME}) がエンジンにありません")


def synthesize(engine: str, session: requests.Session, text: str, kana: str,
               speaker: int) -> bytes:
    query = session.post(f"{engine}/audio_query", params={"text": text, "speaker": speaker},
                         timeout=60)
    query.raise_for_status()
    body = query.json()
    phrases = session.post(f"{engine}/accent_phrases",
                           params={"text": kana, "speaker": speaker, "is_kana": "true"}, timeout=60)
    phrases.raise_for_status()
    body["accent_phrases"] = phrases.json()  # 読みとアクセントだけ、カナで指定したものにする
    wav = session.post(f"{engine}/synthesis", params={"speaker": speaker}, json=body,
                       timeout=120)
    wav.raise_for_status()
    return wav.content


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--engine", default="http://127.0.0.1:50021", help="VOICEVOX エンジンの URL")
    args = p.parse_args()
    session = requests.Session()
    version = session.get(f"{args.engine}/version", timeout=30).json()
    speaker = style_id(args.engine, session)
    OUT.mkdir(parents=True, exist_ok=True)
    for name, (text, kana) in VOICES.items():
        data = normalize(synthesize(args.engine, session, text, kana, speaker))
        (OUT / name).write_bytes(data)
        print(f"{name}: 「{text}」({kana}) {len(data) // 1024} KB "
              f"(VOICEVOX {version}、{SPEAKER_NAME} {speaker})")


if __name__ == "__main__":
    main()
