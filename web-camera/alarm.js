// 検出したときの音を、フンが見えなくなるか、ユーザーが止めるまで鳴らし続ける (#42)。
// 読み込んだだけでは、画面の部品に触らない (Node のテストで読み込めるように)。
// 時計・鳴らし方・タイマーは差し替えられる (テストと、選んだ動画の再生位置を時計にするため)。
//
// 状態は 3 つ:
//  - 待機 (IDLE): 対象を見つけたら鳴動へ (1 回見つけたらすぐ)
//  - 鳴動 (RINGING): 最後に見つけてから clearSec 秒、見つからなければ待機へ。止める操作で「止めた」へ
//  - 止めた (SILENCED): 見つかり続ける間はそのまま。clearSec 秒、見つからなければ待機へ
//    (同じフンが見え続けている間は鳴らさず、一度見えなくなってから見つけたら、新しいフンとして鳴らす)

export const IDLE = "idle";
export const RINGING = "ringing";
export const SILENCED = "silenced";

// 「見えなくなった」と決めるまでの時間。1 回見つからなかっただけでは決めない
// (推論が 1 コマだけ見落とすことや、犬が上に立って隠れることがあるため)
export const CLEAR_SEC = 10;
export const CLEAR_FRAMES = 3; // 検出の間隔が長いときは、その 3 回分
export const GAP_SEC = 1; // 音の終わりから、次に鳴らすまでの間
const POLL_SEC = 0.25; // 鳴動の間、見えなくなったか・次に鳴らす時刻かを確かめる間隔

/** 「見えなくなった」と決めるまでの秒数 (最後に見つけてから)。intervalSec は検出の間隔。 */
export const clearSecFor = (intervalSec) => Math.max(CLEAR_SEC, CLEAR_FRAMES * (Number(intervalSec) || 0));

/**
 * 検出の結果のうち、鳴らす対象のクラス (重ならないように並べる)。
 * targets は対象のクラス (サーバーは /api/health の target_classes、ブラウザ内はモデルの target_classes)。
 * 対象が分からない (空) ときは、すべてのクラスが返ってくるので、検出では決めず、通知の判定 (r.notified) に従う
 * (何にでも鳴らし続けないように)。
 */
export function targetLabels(r, targets) {
  if (targets?.size) return [...new Set(r.detections.map((d) => d.label).filter((l) => targets.has(l)))];
  return [...new Set(r.notified ?? [])];
}

export class Alarm {
  /**
   * @param {object} o
   * @param {number} [o.clearSec] 最後に見つけてから、この秒数見つからなければ「見えなくなった」とする
   * @param {() => number} [o.clock] 見えなくなったかを数える時計 (秒)。選んだ動画では再生位置
   * @param {() => number} [o.now] 鳴らす間隔を数える時計 (秒)
   * @param {(() => Promise<{duration?: number, stop?: () => void}>) | null} [o.ring]
   *   1 回鳴らす (音とバイブ)。duration は鳴っている長さ (秒)、stop は今鳴っている音を止める
   * @param {(state: string, prev: string) => void} [o.onChange] 状態が変わったとき (画面の表示を変える)
   * @param {{setTimeout: Function, clearTimeout: Function}} [o.timers]
   */
  constructor({
    clearSec = CLEAR_SEC, gapSec = GAP_SEC, pollSec = POLL_SEC,
    clock = () => performance.now() / 1000, now = () => performance.now() / 1000,
    ring = null, onChange = () => {}, timers = globalThis,
  } = {}) {
    Object.assign(this, { clearSec, gapSec, pollSec, clock, now, ring, onChange, timers });
    this.state = IDLE;
    this.lastSeen = null;
    this.loop = null; // 鳴動の間の繰り返し (止めたら null。古い繰り返しの続きは、これで見分ける)
  }

  /** 検出の結果が届いたとき。found: 対象を見つけたか。at: そのコマの時刻 (省略すると今)。 */
  update(found, at = this.clock()) {
    this.check(at);
    // 届くのが遅れて、撮ってから clearSec 秒を過ぎたコマは、見つけたことにしない (すぐ「見えなくなった」になるため)
    if (found && this.clock() - at < this.clearSec) {
      this.lastSeen = Math.max(this.lastSeen ?? at, at);
      if (this.state === IDLE) this.set(RINGING);
    }
    return this.state;
  }

  /** 時間がたっただけで、見えなくなったかを確かめる (検出の結果が届かないときも止まるように)。 */
  check(at = this.clock()) {
    if (this.state !== IDLE && at - this.lastSeen >= this.clearSec) this.set(IDLE);
    return this.state;
  }

  /** 止める操作 (鳴動のときだけ)。今鳴っている音もすぐ止める。 */
  silence() {
    if (this.state === RINGING) this.set(SILENCED);
    return this.state;
  }

  /** 監視を止めたとき・動画が終わったとき。音を止めて、待機に戻す。 */
  reset() {
    this.lastSeen = null;
    this.set(IDLE);
  }

  set(next) {
    if (next === this.state) return;
    const prev = this.state;
    this.state = next;
    this.stopLoop();
    // 先に知らせてから鳴らし始める (鳴らし始めてすぐ待機に戻っても、最後の知らせが今の状態になるように)
    this.onChange(next, prev);
    if (next === RINGING && this.state === RINGING) this.startLoop();
  }

  startLoop() {
    if (!this.ring) return;
    this.loop = { nextAt: -Infinity, busy: false, sound: null, timer: null };
    this.poll(this.loop);
  }

  stopLoop() {
    const loop = this.loop;
    this.loop = null;
    if (!loop) return;
    this.timers.clearTimeout(loop.timer);
    try {
      loop.sound?.stop?.();
    } catch { /* もう止まっていた */ }
  }

  poll(loop) {
    if (this.loop !== loop) return;
    loop.timer = null;
    if (this.check() !== RINGING) return; // 見えなくなった (繰り返しは check が止めた)
    if (!loop.busy && this.now() >= loop.nextAt) this.ringOnce(loop);
    loop.timer = this.timers.setTimeout(() => this.poll(loop), this.pollSec * 1000);
  }

  /** 1 回鳴らし、鳴り終わってから gapSec 秒あけて、次に鳴らす時刻を決める。 */
  async ringOnce(loop) {
    loop.busy = true;
    let duration = 0;
    try {
      const sound = await this.ring();
      if (this.loop !== loop) { // 鳴らす準備 (音声の読み込み) の間に止めた
        sound?.stop?.();
        return;
      }
      loop.sound = sound;
      duration = Number(sound?.duration) || 0;
    } catch { /* 鳴らせなくても、次の時刻にまた試す */ }
    if (this.loop !== loop) return;
    loop.busy = false;
    loop.nextAt = this.now() + duration + this.gapSec;
  }
}
