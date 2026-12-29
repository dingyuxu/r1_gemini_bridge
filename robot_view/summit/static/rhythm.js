// Follow the player's hand, not a timer. The only deadlines are for missing input.
import {jpeg, modelStatus, submitFrame} from './common.js';
import * as hand from './hand-input.js';

const local = '镜头识别', remote = '服务端识别';
const clamp = (value, min, max) => Math.max(min, Math.min(value, max));
const lostMs = 330;
// Settle on the third downstroke itself, once two or more consecutive frames have
// agreed for this long (ms). All four fingers out cannot be anything else. Two fingers
// out may be a palm that is still opening, so that has to last a little longer.
const steady = {paper:30, scissors:60};
// A fist is also the windup. It only counts from the third beat on, and must outlast
// the time a hand needs to start opening.
const rockMs = 180;
// Without a verdict this long after the third beat, the round is void.
const giveUpMs = 1150;
// A delayed spoken invitation may still use a throw that is at most this old.
const replayMs = 1150;

// Track the palm, not the fingertips: opening scissors must not cause a new swing.
// Measure both axes in video heights, including when the camera is in portrait mode.
function measure(points, move, time, aspect, originX) {
  if (!points) return {time};
  const [x,y] = points[0], [u,v] = points[9];
  const size = Math.hypot((x-u)*aspect, y-v);
  // Spread the motion estimate over the bases of four fingers. Leave the
  // release/switch detector on its calibrated wrist + middle MCP coordinates.
  const knuckles = (points[5][1]+points[9][1]+points[13][1]+points[17][1])/4;
  return {time, move, x:((.7*x + .3*u)-originX)*aspect, y:.7*y + .3*v,
    palm:.5*(y+knuckles), size};
}

class Swings {
  constructor(holdMs, requireLift = false) {
    this.holdMs = Number.isFinite(holdMs) ? clamp(holdMs,rockMs,600) : rockMs;
    this.requireLift = requireLift;
    this.reset();
  }
  reset() {
    this.beats = this.phase = 0;
    this.height = .35;
    this.ready = this.preparing = this.armed = this.missing = this.slow = false;
    this.still = this.sparse = this.jump = false;
    this.lastSeen = this.lastBeat = this.lastFist = this.lastLift = this.lastPrep = -Infinity;
    this.firstFist = this.firstStable = this.cue = null;
    this.travel = this.rising = this.other = this.fall = 0;
    this.votes = [];
  }
  push(sample) {
    if (this.cue !== null) return this.settle(sample);
    const {time, move, size, x} = sample;
    const y = sample.palm ?? sample.y;
    let gap = time-this.lastSeen;
    // A large swing can briefly clip either edge. Keep the last observed
    // extremum, but never invent a downstroke or relax the final hold on a gap.
    const clipped = (this.armed && this.lastY < .21 && this.bottom-this.top > .14) ||
      (this.beats > 0 && this.lastY > .79 && this.travel > .14);
    const grace = clipped ? 560 : lostMs;
    if (gap > (this.missing || y == null ? grace : 620) ||
        ((this.beats || this.armed) && time-Math.max(this.lastBeat,this.lastLift) > 2200)) {
      this.reset();
      gap = Infinity;
    }
    this.missing = y == null;
    const opening = this.beats === 2 && this.armed;
    // Fingers usually open during the last downstroke. Keep that streak so the
    // third beat itself can settle the round. Nothing is decided before it.
    if (opening) this.vote(sample);
    else this.votes.length = 0;
    if (this.missing) return;
    if (move === 'rock' || sample.looseFist) {
      this.firstFist ??= time;
      this.lastFist = time;
      this.other = 0;
    } else if (!opening) {
      // A single blurred label should not discard a whole game. Do not
      // promote it to a vote or let a sustained open palm generate beats.
      if (time-this.lastFist > 300) return this.reset();
      if (move && this.beats < 2) {
        if (++this.other >= 2) this.reset();
        return;
      }
    }
    if (!Number.isFinite(this.lastSeen)) {
      this.top = this.bottom = this.lastY = this.followY = y;
      this.topX = this.bottomX = x;
      this.peak = time;
      this.size = size;
      this.height = .14;
    }
    this.ready = time-this.firstFist >= 65;
    // Separate low-cost preparation from counting a full reversal. A much
    // larger preceding gesture must not dictate how far the next one travels.
    const threshold = Math.max(clamp(.28*this.size,.028,.035), Math.min(.037,.21*this.travel));
    const delta = this.lastY-y;
    if (!this.jump && this.still && Math.abs(delta) > threshold && gap < 90) {
      this.jump = true;
      return;
    }
    this.jump = false;
    this.sparse ||= Number.isFinite(gap) && gap >= 120;
    this.still = Math.abs(delta) < .005;
    if (delta > .0005) this.rising++;
    else if (delta < -.002) this.rising = 0;
    this.lastY = y;
    this.lastSeen = time;
    this.size += .2*(size-this.size);
    // Drive the display from reversible travel, not the all-time lowest hand
    // position. Clamp the visual gain and ignore small landmark vibrations.
    const span = clamp(this.travel || .6*this.size,.05,.135);
    const change = this.followY-y;
    if (Math.abs(change) > .004) {
      this.height = clamp(this.height+change/span,.14,1);
      this.followY = y;
    }
    if (!this.armed) {
      if (y >= this.bottom) { this.bottom = y; this.bottomX = x; }
      const lift = this.bottom-y;
      // Accept diagonal pumps, not a mostly sideways greeting or a reach.
      const vertical = lift >= .4*Math.abs(x-this.bottomX);
      if (vertical && this.ready && delta > .0005 && this.rising >= 2 && lift >= .55*threshold) {
        this.preparing = true;
        this.lastPrep = time;
      }
      if (lift <= .25*threshold || !vertical || time-this.lastPrep > 450) this.preparing = false;
      this.phase = Math.max(this.phase, (this.beats + .5*Math.min(1,lift/threshold))/3);
      // A first invitation may arrive with the fist already raised. Subsequent
      // rounds require a real lift, not the previous result being lowered.
      if (!this.beats && y <= this.top) { this.top = y; this.topX = x; this.peak = time; }
      // Distinguish a small steady lift from a sudden one-frame location jump.
      const coherent = this.rising >= 2 || lift >= .055 || gap >= 120;
      if (vertical && coherent && lift >= threshold) {
        this.top = y;
        this.topX = x;
        this.peak = time;
      } else if (this.requireLift || this.beats || y-this.top < Math.max(threshold,.4*Math.abs(x-this.topX))) {
        return;
      }
      this.preparing = this.armed = true;
      this.lastLift = time;
    }
    if (y <= this.top) { this.top = y; this.topX = x; this.peak = time; }
    const drop = y-this.top, excursion = this.bottom-this.top;
    // Count a clear reversal even if the hand does not return to its starting
    // height. Keep the third downstroke deeper before accepting finger votes.
    const depth = this.beats === 2 ? .68 : this.sparse ? .50 : .56;
    const target = Math.max(threshold, .4*Math.abs(x-this.topX),
      Math.min(this.beats === 2 ? .18 : .135,depth*excursion));
    if (drop < target) {
      this.phase = Math.max(this.phase, (this.beats + .5 + .5*drop/target)/3);
      return;
    }
    this.armed = this.preparing = this.sparse = false;
    this.travel = Math.max(drop,excursion);
    this.bottom = y;
    this.bottomX = x;
    if (time-this.lastBeat < 180) {
      this.phase = this.beats/3;
      return;
    }
    this.lastBeat = time;
    this.phase = ++this.beats/3;
    if (this.beats < 3) return;
    this.cue = time;
    this.fall = time-this.peak;
    // From this frame on a fist is a throw, not the windup.
    if (move === 'rock') this.vote(sample);
    return this.decide(time);
  }
  // Count consecutive frames with the same label. A different label, a hand that
  // left the frame or an inference stall starts over. The hand need not be still.
  vote({time, move}) {
    const votes = this.votes, last = votes.at(-1);
    if (!move || move !== last?.move || time-last.time > 250) votes.length = 0;
    if (move && (move !== 'rock' || this.cue !== null)) votes.push({time, move});
  }
  decide(time) {
    const votes = this.votes, move = votes.at(-1)?.move;
    if (!move) return;
    // A slow swing reaches the beat well before it stops, and its hand opens just as
    // slowly: a fist must also outlast the time the fall has taken so far.
    const ms = move === 'rock' ? Math.max(this.holdMs,Math.min(600,this.fall)) : steady[move];
    if (votes.length < 2 || time-votes[0].time < ms) return;
    this.firstStable = votes[0].time;
    return move;
  }
  settle(sample) {
    const {time, y} = sample;
    const gap = time-this.lastSeen;
    if (gap > (this.missing || y == null ? lostMs : 700)) return null;
    this.missing = y == null;
    if (!this.missing) {
      this.slow ||= gap > 180;
      this.lastSeen = time;
    }
    if (time-this.cue > giveUpMs + (this.slow ? 800 : 0)) return null;
    this.vote(sample);
    return this.decide(time);
  }
}

function nextFrame(video, signal) {
  return new Promise(resolve => {
    const id = video.requestVideoFrameCallback ? video.requestVideoFrameCallback(done) : setTimeout(done, 34);
    function done() {
      signal.removeEventListener('abort', cancel);
      resolve();
    }
    function cancel() {
      if (video.cancelVideoFrameCallback) video.cancelVideoFrameCallback(id);
      else clearTimeout(id);
      done();
    }
    signal.addEventListener('abort', cancel, {once:true});
  });
}

async function* frames(video, signal, warming, origin, serverFallback = false) {
  const stream = video.srcObject, start = performance.now();
  let last = -Infinity, lastFrame, upcoming, checking = !hand.available();
  if (checking) modelStatus.then(status => {
    if (!signal.aborted && status.browser_hand) hand.warmUp();
  }).catch(() => {}).finally(() => { checking = false; });
  const current = () => !signal.aborted && stream && stream === video.srcObject && !video.paused;
  while (current()) {
    await (upcoming ?? nextFrame(video, signal));
    upcoming = null;
    if (!current()) return;
    const time = performance.now();
    const browser = hand.available();
    if (!browser && (checking || hand.loading()) && (warming || time-start < 4000)) continue;
    if (!browser && !serverFallback) return;
    if (video.readyState < 2 || time-last < (warming ? 45 : browser ? 15 : 90)) continue;
    // Older browsers poll: a stalled camera must not cast the same vote twice.
    if (!video.requestVideoFrameCallback) {
      const frame = video.getVideoPlaybackQuality?.().totalVideoFrames || video.currentTime;
      if (frame != null && frame === lastFrame) continue;
      lastFrame = frame;
    }
    last = time;
    let result;
    if (browser) {
      // Watch for a fresh frame during inference. Never queue bitmaps: when
      // the worker becomes free, sample the latest available frame only.
      if (!warming && video.requestVideoFrameCallback) upcoming = nextFrame(video, signal);
      result = await hand.observe(video, signal);
      if (!result) continue;
    } else {
      // Only a separately opted-in round can send bounded JPEGs. Never queue requests.
      const deadline = AbortSignal.any([signal, AbortSignal.timeout(1500)]);
      const expired = new Promise(resolve => deadline.addEventListener('abort', () => resolve(null), {once:true}));
      try {
        const body = await Promise.race([jpeg(video, 480), expired]);
        if (!body || !current()) return;
        if (hand.available()) continue;
        const data = await submitFrame('/api/gesture', body, deadline);
        result = {move:data.gesture, points:data.landmarks};
      } catch { return; }
    }
    if (!current()) return;
    const valid = Array.isArray(result.points) && result.points.length === 21 &&
      result.points.every(p => Number.isFinite(p?.[0]) && Number.isFinite(p?.[1]));
    const points = valid ? result.points : null;
    const move = points && ['rock','paper','scissors'].includes(result.move) ? result.move : null;
    if (points) origin.x ??= points[0][0];
    const sample = measure(points, move, time, video.videoWidth/video.videoHeight, origin.x);
    if (points && !move && result.looseFist) sample.looseFist = true;
    yield {sample, points:warming ? null : points, source:browser ? local : remote};
  }
}

// Speech recognition may emit the invitation after the first two swings. Only while
// both mic and camera are enabled: retain four seconds of scalar measurements in RAM,
// never images, landmark arrays, absolute x coordinates or a persistent player identity.
let warm;
export function recentSwing() {
  if (!warm) return false;
  const {lastPrep,lastLift,lastBeat} = warm.meter;
  return performance.now()-Math.max(lastLift,lastBeat,lastPrep) < 950;
}
export function stopWarmup() {
  warm?.controller.abort();
  warm = null;
}
export function startWarmup(video) {
  if (warm?.video === video && warm.stream === video.srcObject) return;
  stopWarmup();
  if (!video.srcObject) return;
  const job = warm = {video, stream:video.srcObject, controller:new AbortController(), history:[], origin:{}, meter:new Swings()};
  async function monitor() {
    for await (const {sample} of frames(video, job.controller.signal, true, job.origin)) {
      if (warm !== job) return;
      if (job.meter.push(sample) !== undefined) job.meter.reset();
      job.history.push(sample);
      while (sample.time-job.history[0].time > 4000) job.history.shift();
    }
  }
  monitor().catch(() => {}).finally(() => { if (warm === job) stopWarmup(); });
}

// An optional local calibration may lengthen the fist window, never shorten it.
// `cue` on a progress event fires once; `cue` on the result is its capture timestamp.
export async function followRhythm(video, signal, onProgress, options = {}) {
  const reuse = !options.freshRound && warm?.video === video && warm.stream === video.srcObject;
  const history = reuse ? warm.history : [], origin = reuse ? warm.origin : {};
  stopWarmup(); // A later round cannot consume the same swings.
  const tracker = new Swings(options.holdMs, options.freshRound);
  // In a match the caller owns the reader until exit. Never interrupt a
  // swing just because the player spent a while chatting between rounds.
  const limit = options.continuous ? signal : AbortSignal.any([signal, AbortSignal.timeout(18000)]);
  let source = '', notified = false;
  const result = move => ({move:limit.aborted ? null : move, source, cue:tracker.cue});
  const report = (sample, points) => {
    const {beats, phase, height, firstStable, ready, preparing, armed, missing} = tracker;
    const cue = !notified && tracker.cue !== null;
    notified ||= cue;
    onProgress({beats, phase, height, firstStable, ready, preparing, armed, missing, points,
      move:sample.move ?? null, time:sample.time, cue});
  };
  if (limit.aborted) return result(null);
  const now = performance.now();
  if (history.length && now-history.at(-1).time <= lostMs) {
    let verdict, latest;
    for (const sample of history) {
      latest = sample;
      if (verdict !== undefined) { tracker.reset(); verdict = undefined; }
      verdict = tracker.push(sample);
      if (verdict && now-sample.time < replayMs) break;
    }
    const recent = tracker.preparing || now-Math.max(tracker.lastLift,tracker.lastBeat) <= 1200;
    if (!recent || now-tracker.lastSeen > (verdict ? replayMs : lostMs) || verdict === null) tracker.reset();
    else {
      source = local;
      report(latest, null);
      if (verdict) return result(verdict);
    }
  }
  for await (const frame of frames(video, limit, false, origin, options.serverFallback === true)) {
    if (limit.aborted) break;
    source = frame.source;
    const verdict = tracker.push(frame.sample);
    report(frame.sample, frame.points);
    if (verdict !== undefined) return result(verdict);
  }
  return result(null);
}
