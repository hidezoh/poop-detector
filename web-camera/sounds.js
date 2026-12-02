// 検出したときに鳴らす音。設定の「検出したときの音」で選ぶ。
// - ずんだもんの声: VOICEVOX で作った音声ファイル (sounds/*.wav、VOICEVOX:ずんだもん。作り方は scripts/make_voice.py)
// - サイレン・目覚まし・ピピッ: Web Audio で、その場で作る (ファイルなし)
// 鳴らすには、ユーザーの操作 (ボタンを押すなど) の中で AudioContext を作っておく必要がある。

/** 選べる音。value は設定に保存する値。 */
export const ALERT_SOUNDS = ["zundamon", "zundamon_nanoda", "siren", "alarm", "beep", "off"];

export const VOICE_FILES = {
  zundamon: "sounds/zundamon-unchi.wav",
  zundamon_nanoda: "sounds/zundamon-unchi-nanoda.wav",
};

const voices = new Map(); // URL → デコードした音 (Promise)

/** 音声ファイルを読み込んでデコードする (1 回だけ。失敗したら次にやり直す)。 */
function loadVoice(ctx, url) {
  if (!voices.has(url)) {
    const p = fetch(url)
      .then((res) => {
        if (!res.ok) throw new Error(`音声を取得できません (${res.status})`);
        return res.arrayBuffer();
      })
      // 古い Safari の decodeAudioData は Promise を返さないので、コールバックで受け取る
      .then((data) => new Promise((resolve, reject) => ctx.decodeAudioData(data, resolve, reject)));
    p.catch(() => voices.delete(url));
    voices.set(url, p);
  }
  return voices.get(url);
}

/**
 * start 秒から dur 秒、freq Hz の音を鳴らす。freq に [[時刻, 周波数], ...] を渡すと、その間を滑らかに変える。
 * 作った音は nodes に入れる (途中で止めるため)。
 */
function tone(ctx, nodes, { type = "sine", freq, start, dur, gain = 0.2 }) {
  const osc = ctx.createOscillator();
  nodes.push(osc);
  const amp = ctx.createGain();
  osc.type = type;
  if (Array.isArray(freq)) {
    osc.frequency.setValueAtTime(freq[0][1], start);
    for (const [at, f] of freq.slice(1)) osc.frequency.linearRampToValueAtTime(f, start + at);
  } else {
    osc.frequency.setValueAtTime(freq, start);
  }
  // 端でプツッと鳴らないように、少しだけ立ち上げて、最後は小さくして止める
  amp.gain.setValueAtTime(0.0001, start);
  amp.gain.exponentialRampToValueAtTime(gain, start + 0.01);
  amp.gain.setValueAtTime(gain, start + Math.max(0.01, dur - 0.03));
  amp.gain.exponentialRampToValueAtTime(0.0001, start + dur);
  osc.connect(amp).connect(ctx.destination);
  osc.start(start);
  osc.stop(start + dur + 0.01);
}

// その場で作る音。鳴らす時刻 t からの長さ (秒) を返す (鳴らし続けるときの間隔に使う)
const SYNTH = {
  /** ピピッ (以前からの音)。 */
  beep(ctx, nodes, t) {
    for (const [i, freq] of [880, 660, 880].entries()) tone(ctx, nodes, { freq, start: t + i * 0.22, dur: 0.2 });
    return 0.64;
  },
  /** サイレン: 低い音と高い音の間を 3 往復する (約 3.6 秒)。 */
  siren(ctx, nodes, t) {
    const sweep = [];
    for (let i = 0; i < 3; i++) sweep.push([i * 1.2, 600], [i * 1.2 + 0.6, 1300]);
    sweep.push([3.6, 600]);
    tone(ctx, nodes, { type: "sawtooth", freq: sweep, start: t, dur: 3.6, gain: 0.15 });
    return 3.6;
  },
  /** 目覚まし: ピピピピッを 3 回。 */
  alarm(ctx, nodes, t) {
    for (let g = 0; g < 3; g++) {
      for (let i = 0; i < 4; i++) {
        tone(ctx, nodes, { type: "square", freq: 2000, start: t + g * 0.85 + i * 0.13, dur: 0.08, gain: 0.12 });
      }
    }
    return 2 * 0.85 + 3 * 0.13 + 0.08;
  },
};

/** 鳴らした音を、途中で止められるようにする (まだ鳴っていない音も鳴らさない)。 */
function handle(duration, nodes) {
  return {
    duration,
    stop() {
      for (const n of nodes) {
        try {
          n.stop();
        } catch { /* もう止まっている */ }
      }
    },
  };
}

/**
 * id の音を 1 回鳴らす ("off" と、AudioContext がないときは何もしない)。
 * 戻り値は { duration: 鳴っている長さ (秒), stop(): 途中で止める }。
 */
export async function playAlert(ctx, id) {
  if (!ctx || id === "off") return handle(0, []);
  await ctx.resume?.();
  const t = ctx.currentTime + 0.02;
  if (VOICE_FILES[id]) {
    const buffer = await loadVoice(ctx, VOICE_FILES[id]);
    const src = ctx.createBufferSource();
    src.buffer = buffer;
    src.connect(ctx.destination);
    src.start(t);
    return handle(buffer.duration || 0, [src]);
  }
  const nodes = [];
  const duration = (SYNTH[id] ?? SYNTH.beep)(ctx, nodes, t);
  return handle(duration, nodes);
}
