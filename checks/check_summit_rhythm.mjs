// node --test checks/check_summit_rhythm.mjs (Node 24, synthetic camera only).
import assert from 'node:assert/strict';
import {registerHooks} from 'node:module';
import test from 'node:test';
import {setImmediate} from 'node:timers/promises';

let now = 0, reading, uploads = 0;
globalThis.performance = {now:() => now};
globalThis.fetch = async path => {
  if (path === '/api/status') return Response.json({browser_hand:true});
  if (path === '/api/gesture') {
    uploads++;
    return Response.json({gesture:reading.move, landmarks:reading.points});
  }
  throw new Error(`Unexpected request: ${path}`);
};
const hand = await import('../robot_view/summit/static/hand-input.js');
const {followRhythm, startWarmup, stopWarmup, recentSwing} = await import('../robot_view/summit/static/rhythm.js');

function camera(t, options = {}) {
  const controller = new AbortController();
  const events = [];
  let next, result, done;
  const video = {
    srcObject:{}, videoWidth:1280, videoHeight:720, paused:false, readyState:2,
    requestVideoFrameCallback(callback) { next = callback; return 42; },
    cancelVideoFrameCallback(id) { assert.equal(id,42); next = null; },
  };
  t.after(() => { controller.abort(); stopWarmup(); });
  function play() {
    done = followRhythm(video,controller.signal,e => events.push(e),options).then(r => result = r);
    return done;
  }
  async function frame(y, move = 'rock', dt = 40, size = .11, x = .5, looseFist = false) {
    now += dt;
    const points = y === null ? null : Array.from({length:21},(_,i) => [x,i === 9 ? y-size : y]);
    reading = {move:points && move,points,looseFist};
    const callback = next;
    next = null;
    callback?.();
    await setImmediate();
  }
  async function swing(dt = 40, base = .65, height = .23, size = .11) {
    for (const h of [0,.4,.8,1,.8,.4,0]) await frame(base-h*height,'rock',dt,size);
  }
  async function hold(move, n = 15) {
    for (let i = 0; i < n; i++) await frame(.65,move);
  }
  return {controller,video,events,play,frame,swing,hold,get result(){return result;},get done(){return done;}};
}

test('no worker: no camera upload without explicit permission, even for warmup', async t => {
  const c = camera(t,{serverFallback:'true'});
  startWarmup(c.video);
  await c.frame(.6);
  c.play();
  await c.frame(.6);
  await c.frame(.6);
  assert.deepEqual(c.result,{move:null,source:'',cue:null});
  assert.equal(uploads,0);
});

test('opted-in fallback samples landmarks, not one fixed-time still', async t => {
  globalThis.document = {createElement:() => ({getContext:() => ({drawImage(){}}),toBlob:cb => cb(new Blob())})};
  const c = camera(t,{serverFallback:true});
  c.play();
  for (let i = 0; i < 3; i++) await c.swing(110);
  await c.hold('scissors');
  assert.equal(c.result?.move,'scissors');
  assert.equal(c.result.source,'服务端识别');
  assert.ok(uploads >= 10);
  uploads = 0;
});

test('cancellation while a fallback JPEG is encoding sends no frame', async t => {
  const c = camera(t,{serverFallback:true});
  let encoded;
  globalThis.document = {createElement:() => ({getContext:() => ({drawImage(){}}),toBlob:cb => {encoded = cb;}})};
  c.play();
  await c.frame(.5);
  await c.frame(.5,'rock',120);
  c.controller.abort();
  assert.equal((await c.done).move,null);
  encoded(new Blob());
  await setImmediate();
  assert.equal(uploads,0);
});

let worker;
function localCamera(t, options) {
  globalThis.Worker = class {
    constructor(url) {
      assert.match(url.href,/hand-worker\.js\?v=/);
      worker = this;
    }
    postMessage({id}) { this.onmessage({data:{id,...reading}}); }
    terminate() {}
  };
  globalThis.OffscreenCanvas = class {};
  globalThis.createImageBitmap = async () => ({close(){}});
  hand.warmUp();
  worker.onmessage({data:{ready:true}});
  t.after(() => assert.equal(uploads,0));
  return camera(t, options);
}

for (const [move, cadence] of [['paper',[40,40,40]],['scissors',[180,145,220]],['rock',[60,155,40]]]) {
  test(`third descent at ${cadence.join('/')} ms per frame: ${move}`, async t => {
    const c = localCamera(t,{serverFallback:true});
    c.play();
    await c.hold('rock',16);
    await c.swing(cadence[0]);
    await c.swing(cadence[1]);
    assert.equal(c.events.at(-1).beats,2);
    assert.equal(c.events.some(e => e.cue),false);
    await c.swing(cadence[2]);
    assert.equal(c.events.at(-1).beats,3);
    assert.equal(c.result,undefined);
    await c.hold(move);
    assert.equal(c.result?.move,move);
    const cues = c.events.filter(e => e.cue);
    assert.equal(cues.length,1);
    assert.equal(cues[0].time,c.result.cue);
    assert.equal(cues[0].phase,1);
    assert.ok(c.events.every(e => e.phase >= 0 && e.phase <= 1 && e.points.length === 21));
    assert.ok(c.events.filter(e => e.time > c.result.cue && e.move === move).length >= 2);
  });
}

test('light preparatory lift is visible before the first downstroke, not counted by itself',async t => {
  const c = localCamera(t,{freshRound:true});
  c.play();
  await c.hold('rock',6);
  assert.equal(c.events.at(-1).ready,true);
  const rest = c.events.at(-1).height;
  for (const y of [.644,.636,.628]) await c.frame(y);
  assert.equal(c.events.at(-1).preparing,true);
  assert.ok(c.events.at(-1).height > rest+.15);
  assert.equal(c.events.at(-1).beats,0);
  await c.hold('rock');
  assert.equal(c.events.at(-1).beats,0);
});

for (const [label,amplitudes,size] of [
  ['small close-up',[.045,.045,.045],.20],
  ['small distant',[.032,.036,.034],.06],
  ['large to small',[.49,.052,.047],.14],
  ['mixed',[.055,.46,.062],.15],
]) test(`three ${label} swings count once each`,async t => {
  const c = localCamera(t,{freshRound:true});
  c.play();
  for (const [i,h] of amplitudes.entries()) {
    await c.swing(55,.65,h,size);
    assert.equal(c.events.at(-1).beats,i+1);
  }
  await c.hold('paper');
  assert.equal(c.result?.move,'paper');
  assert.equal(c.events.filter(e=>e.cue).length,1);
});

test('big swings tolerate a partially observed return and one blurry hand label',async t => {
  const c = localCamera(t,{freshRound:true});
  c.play();
  for (const y of [.78,.65,.48,.25,.18,.27,.39,.50]) await c.frame(y);
  assert.equal(c.events.at(-1).beats,1);
  for (const y of [.5,.4,.25,.15,.27,.42,.55]) await c.frame(y,y===.15?'scissors':'rock');
  assert.equal(c.events.at(-1).beats,2);
  await c.swing(50,.55,.18);
  for(let i=0;i<14;i++) await c.frame(.55,'scissors');
  assert.equal(c.result?.move,'scissors');
});

test('brief loss near frame edge preserves a real lift, not a missing beat',async t => {
  const c = localCamera(t,{freshRound:true});
  c.play();
  await c.swing(50,.65,.25);
  for(const y of [.52,.34,.16,.10]) await c.frame(y,'rock',50);
  await c.frame(null,null,170);
  await c.frame(null,null,190);
  assert.equal(c.events.at(-1).beats,1);
  for(const y of [.12,.24,.47,.63]) await c.frame(y,'rock',55);
  assert.equal(c.events.at(-1).beats,2);
  await c.swing();
  await c.hold('scissors');
  assert.equal(c.result?.move,'scissors');
});

test('slow, shallow sweeps are recognized even at 60 FPS', async t => {
  const c = localCamera(t,{freshRound:true});
  c.play();
  for(let i=0;i<3;i++) {
    for(let k=0;k<=78;k++) await c.frame(.65-.018*(1-Math.cos(2*Math.PI*k/78)),'rock',16,.07);
    assert.equal(c.events.at(-1).beats,i+1);
  }
  await c.hold('scissors');
  assert.equal(c.result?.move,'scissors');
});

test('a sideways sweep and isolated wrist glitches do not count as fist pumps', async t => {
  for (const kind of ['sideways','spikes','short plateau']) {
    const c = localCamera(t,{freshRound:true});
    c.play();
    await c.hold('rock',6);
    for(let i=0;i<6;i++) {
      for(const n of [0,.2,.5,.8,1,.8,.5,.2,0,0]) {
        if (kind==='sideways') await c.frame(.65-.043*n,'rock',40,.11,.4+.17*n);
        else if (kind==='short plateau') await c.frame(n>=.8 ? .603 : .65,'rock',40);
        else await c.frame(n===1 ? .603 : .65,'rock',40);
      }
    }
    assert.ok(c.events.every(e=>e.beats===0),kind);
    assert.equal(c.result,undefined);
    c.controller.abort();
    await c.done;
  }
});

test('light preparation during speech is noticed, but a static fist does not trigger the chant',async t => {
  const c = localCamera(t);
  startWarmup(c.video);
  for(let i=0;i<6;i++) await c.frame(.65,'rock',60);
  assert.equal(recentSwing(),false);
  for(const y of [.644,.636,.628]) await c.frame(y,'rock',60);
  assert.equal(recentSwing(),true);
  c.play();
  assert.equal(c.events.at(-1).preparing,true);
  assert.equal(c.events.at(-1).beats,0);
  stopWarmup();
  assert.equal(recentSwing(),false);
});

test('relaxed fist can lift but is not a final rock vote',async t => {
  const c = localCamera(t,{freshRound:true});
  c.play();
  for(let i=0;i<3;i++) {
    for (const y of [.65,.63,.61,.59,.61,.63,.65]) await c.frame(y,null,55,.12,.5,true);
  }
  assert.equal(c.events.at(-1).beats,3);
  for(let i=0;i<14;i++) await c.frame(.65,null,40,.12,.5,true);
  assert.equal(c.result,undefined);
  await c.hold('paper',11);
  assert.equal(c.result?.move,'paper');
});

test('prolonged loss even at an edge clears preparation, not a phantom swing',async t => {
  const c = localCamera(t,{freshRound:true});
  c.play();
  for(const y of [.62,.53,.28,.10]) await c.frame(y,'rock',75);
  await c.frame(null,null,600);
  await c.hold('rock',12);
  assert.ok(c.events.every(e=>e.beats===0));
});

test('wrist height follows both halves of the swing, independently of beat progress', async t => {
  const c = localCamera(t);
  c.play();
  await c.swing(40);
  const heights = c.events.map(e=>e.height);
  assert.ok(Math.max(...heights) > .9);
  assert.ok(heights.at(-1) < .25);
  assert.equal(c.events.at(-1).beats,1);
  c.controller.abort();
});

for (const [move,frames,ms] of [['paper',2,80],['scissors',3,120],['rock',5,200]]) {
  test(`${move} is answered ${ms} ms after the third beat, without a hold`, async t => {
    const c = localCamera(t);
    c.play();
    for (let i=0; i<3; i++) await c.swing();
    assert.equal(c.result,undefined,'the windup fist is not a throw');
    const cue = now;
    await c.hold(move,frames-1);
    assert.equal(c.result,undefined,'one frame short of a verdict');
    await c.hold(move,1);
    assert.equal(c.result.move,move);
    assert.equal(c.result.cue,cue);
    const last = c.events.at(-1);
    assert.equal(last.time-cue,ms);
    assert.equal(last.firstStable,move === 'rock' ? cue : cue+40);
  });
}

test('a hand that opens during the third downstroke is answered on the beat itself', async t => {
  for (const [move,open] of [['paper',2],['scissors',3]]) {
    const c = localCamera(t);
    c.play();
    await c.swing(); await c.swing();
    // Up as a fist; the fingers come out over the last frames of the way down.
    const path = [.65,.558,.466,.42,.466,.558,.65];
    for (const [i,y] of path.entries()) {
      assert.equal(c.result,undefined,move);
      await c.frame(y,i >= path.length-open ? move : 'rock');
    }
    assert.equal(c.result?.move,move);
    assert.equal(c.result.cue,now);
    assert.equal(c.events.at(-1).cue,true);
    assert.equal(c.events.at(-1).beats,3);
  }
});

test('an open hand before the third downstroke settles nothing until the beat', async t => {
  const c = localCamera(t);
  c.play();
  await c.swing(); await c.swing();
  for (const y of [.65,.558,.466,.42]) await c.frame(y);
  for (let i=0; i<10; i++) await c.frame(.42,'paper');
  assert.equal(c.events.at(-1).beats,2);
  assert.equal(c.result,undefined);
  for (const y of [.466,.558]) await c.frame(y,'paper');
  assert.equal(c.result,undefined);
  await c.frame(.65,'paper');
  assert.equal(c.result?.move,'paper');
  assert.equal(c.result.cue,now);
  assert.equal(c.events.filter(e=>e.cue).length,1);
});

test('60 Hz camera: two frames 16 ms apart are not yet a verdict, the third one is', async t => {
  const c = localCamera(t);
  c.play();
  for (let i=0; i<3; i++) await c.swing(40);
  const cue = now;
  for (let i=0; i<2; i++) await c.frame(.65,'paper',16);
  assert.equal(c.result,undefined);
  await c.frame(.65,'paper',16);
  assert.equal(c.result?.move,'paper');
  assert.equal(c.events.at(-1).time-cue,48);
});

test('a slow swing delays rock by the time its fall took, and still ends in rock', async t => {
  const c = localCamera(t,{freshRound:true});
  c.play();
  for (let i=0;i<3;i++) {
    for (let k=0;k<=78;k++) await c.frame(.65-.018*(1-Math.cos(2*Math.PI*k/78)),'rock',16,.07);
  }
  const cue = c.events.find(e=>e.cue).time;
  assert.ok(now-cue > 180,'this fist has already outlasted the window of a brisk throw');
  assert.equal(c.result,undefined,'the hand may still open at the end of a slow swing');
  await c.hold('rock',8);
  assert.equal(c.result?.move,'rock');
  const waited = c.events.at(-1).time-cue;
  assert.ok(waited > 400 && waited < 480,`${waited} ms`);
});

test('a shape that changes before it is confirmed is superseded by the next one',async t => {
  // A fist that opens late, a palm passing through two fingers, one blurred frame, a late fist.
  for (const [initial,n,last,frames] of [['rock',4,'paper',2],['scissors',2,'paper',2],['paper',1,'scissors',3],['scissors',2,'rock',6]]) {
    const c = localCamera(t);
    c.play();
    for (let i=0; i<3; i++) await c.swing();
    await c.hold(initial,n);
    assert.equal(c.result,undefined,initial);
    const changed = now;
    await c.hold(last,frames-1);
    assert.equal(c.result,undefined,last);
    await c.hold(last,1);
    assert.equal(c.result?.move,last);
    assert.equal(c.events.at(-1).firstStable,changed+40);
  }
});

test('a hand still in motion is read; a missing frame or an inference stall starts the count over',async t => {
  for (const kind of ['horizontal','vertical']) {
    const c = localCamera(t);
    c.play();
    for (let i=0; i<3; i++) await c.swing();
    for (let i=0; i<3; i++) {
      assert.equal(c.result,undefined,kind);
      await c.frame(kind==='vertical' ? .65+.012*i : .65,'scissors',40,.11,kind==='horizontal' ? .5+.01*i : .5);
    }
    assert.equal(c.result?.move,'scissors',kind);
  }
  for (const kind of ['missing','stall']) {
    const c = localCamera(t);
    c.play();
    for (let i=0; i<3; i++) await c.swing();
    await c.hold('scissors',2);
    if (kind==='missing') await c.frame(null,null);
    await c.frame(.65,'scissors',kind==='stall' ? 300 : 40);
    await c.hold('scissors',1);
    assert.equal(c.result,undefined,kind);
    await c.hold('scissors',1);
    assert.equal(c.result?.move,'scissors',kind);
  }
});

test('continuous play ignores the previous pose until a new fist lift',async t => {
  const c = localCamera(t,{continuous:true,freshRound:true});
  c.play();
  await c.frame(.4); await c.frame(.55); await c.frame(.65);
  await c.hold('rock',30);
  assert.equal(c.events.at(-1).beats,0);
  await c.frame(.65,'rock',22000);
  for (let i=0; i<3; i++) await c.swing();
  await c.hold('scissors');
  assert.equal(c.result?.move,'scissors');
});

test('stationary jitter, open-hand waves, and short rebounds do not earn beats', async t => {
  const c = localCamera(t);
  c.play();
  for (let i = 0; i < 50; i++) await c.frame(.5 + .015*Math.sin(i));
  for (let i = 0; i < 5; i++) {
    await c.frame(.23);
    for (let j = 0; j < 9; j++) await c.frame(.5);
  }
  for (let i = 0; i < 20; i++) await c.frame(.5 + .14*Math.sin(i),'paper');
  assert.ok(c.events.every(e => e.beats === 0));
  await c.swing(50);
  for (let i = 0; i < 8; i++) await c.frame(.65 - .035*(i%2));
  assert.equal(c.events.at(-1).beats,1);
  await c.frame(null,null,400);
  assert.equal(c.events.at(-1).beats,0);
  await c.swing(50);
  assert.equal(c.events.at(-1).beats,1);
  c.controller.abort();
  assert.equal((await c.done).move,null);
});

test('small distant hand, brief occlusion, late opening fist and ambiguous release', async t => {
  const c = localCamera(t,{holdMs:420});
  c.play();
  await c.swing(50,.65,.082,.052);
  await c.frame(null,null,100);
  await c.swing(50,.65,.082,.052);
  await c.swing(50,.65,.082,.052);
  assert.equal(c.events.at(-1).beats,3);
  await c.hold('rock',8);
  assert.equal(c.result,undefined);
  await c.hold(null,2);
  await c.hold('scissors',1);
  await c.hold('paper',1);
  assert.equal(c.result,undefined);
  await c.hold('paper',1);
  assert.equal(c.result?.move,'paper');
});

test('sparse frames miss the bottom of swing two but capture a clear reversal before release', async t => {
  const c = localCamera(t);
  c.play();
  // A throttled browser can sample the two sides, not the full depth, of a wave.
  for (const [y,dt] of [[.51,100],[.61,99],[.66,223],[.78,160],[.73,83],[.66,157],
                       [.50,372],[.56,367],[.58,170],[.68,67],[.57,221],[.51,279],[.55,133]]) {
    await c.frame(y,'rock',dt,.16);
  }
  assert.equal(c.events.at(-1).beats,2);
  assert.equal(c.result,undefined);
  for (const y of [.85,.87,.89,.90,.91]) await c.frame(y,'scissors',130,.16);
  assert.equal(c.result?.move,'scissors');
  assert.equal(c.events.filter(e=>e.cue).length,1);
});

test('a render stall after the third swing waits for fresh votes, not a false loss', async t => {
  const c = localCamera(t);
  c.play();
  for (let i=0; i<3; i++) await c.swing(50);
  assert.equal(c.events.at(-1).beats,3);
  await c.frame(.65, 'rock', 365);
  assert.equal(c.result,undefined);
  await c.frame(.65, 'scissors', 190);
  assert.equal(c.result,undefined,'one frame is never a verdict');
  await c.frame(.65, 'scissors', 240);
  assert.equal(c.result?.move,'scissors');
});

test('at 10 frames per second two consistent frames are enough', async t => {
  for (const move of ['paper','scissors']) {
    const c = localCamera(t);
    c.play();
    for (let i=0; i<3; i++) await c.swing(100);
    const cue = now;
    await c.frame(.65,move,100);
    assert.equal(c.result,undefined,move);
    await c.frame(.65,move,100);
    assert.equal(c.result?.move,move);
    assert.equal(c.events.at(-1).time-cue,200);
  }
});

test('post-cue disappearance and conflicting predictions never score', async t => {
  for (const hidden of [false,true]) {
    const c = localCamera(t);
    c.play();
    for (let i = 0; i < 3; i++) await c.swing();
    for (let i = 0; i < 30; i++) await c.frame(hidden ? null : .65, i%2 ? 'paper' : 'rock');
    assert.equal(c.result?.move,null);
    assert.ok(c.result.cue);
  }
});

test('spoken invitation consumes only recent same-stream pre-roll, once', async t => {
  for (const kind of ['same','stale','switched','stopped']) {
    const c = localCamera(t);
    startWarmup(c.video);
    await c.swing(80);
    startWarmup(c.video);
    await c.swing(80);
    if (kind === 'switched') c.video.srcObject = {};
    if (kind === 'stale') now += 4500;
    if (kind === 'stopped') stopWarmup();
    c.play();
    await c.swing();
    assert.equal(c.events.at(-1).beats,kind === 'same' ? 3 : 1);
    if (kind === 'same') {
      await c.hold('rock');
      assert.equal(c.result?.move,'rock');
      c.play();
      await c.swing();
      assert.equal(c.events.at(-1).beats,1);
    }
    c.controller.abort();
    await c.done;
  }
});

test('a delayed invitation can already include the third descent, not a fourth swing', async t => {
  const c = localCamera(t);
  startWarmup(c.video);
  for (let i = 0; i < 3; i++) await c.swing(80);
  await c.hold('paper',12);
  c.play();
  await setImmediate();
  assert.equal(c.result?.move,'paper');
  assert.equal(c.events.length,1);
  assert.equal(c.events[0].points,null);
  assert.equal(c.events[0].cue,true);
  assert.ok(c.result.cue < now);
});

test('delayed speech uses the actual release sample rather than later idle frames', async t => {
  const c = localCamera(t);
  startWarmup(c.video);
  for (let i=0; i<3; i++) await c.swing(80);
  for (let i=0; i<12; i++) await c.frame(.65,'scissors',80);
  c.play();
  await setImmediate();
  assert.equal(c.result?.move,'scissors');
  assert.ok(now-c.events[0].time >= 400);
  assert.equal(c.events[0].move,'scissors');
});

test('a raised initial fist and an opening hand during the final downswing', async t => {
  const c = localCamera(t);
  c.play();
  for (const y of [.4,.4,.42,.48,.6,.65]) await c.frame(y);
  await c.swing();
  for (const y of [.56,.5,.4]) await c.frame(y);
  for (const y of [.46,.5,.6,.65]) await c.frame(y,'scissors');
  await c.hold('scissors');
  assert.equal(c.result?.move,'scissors');
  assert.equal(c.events.find(e => e.cue)?.move,'scissors');
});

test('abort while bitmap is being prepared closes late frame and cancels further callbacks', async t => {
  const c = localCamera(t);
  let finish, closed = 0;
  globalThis.createImageBitmap = () => new Promise(resolve => { finish = resolve; });
  c.play();
  await c.frame(.5);
  c.controller.abort();
  assert.equal((await c.done).move,null);
  finish({close(){ closed++; }});
  await setImmediate();
  assert.equal(closed,1);
  assert.equal(c.events.length,0);
});

test('transfer native frames without a bitmap copy, then fall back locally if unsupported', async t => {
  const c = localCamera(t);
  let transfers = 0, copies = 0;
  const post = worker.postMessage;
  globalThis.VideoFrame = class { constructor(source){ assert.equal(source,c.video); } };
  globalThis.createImageBitmap = async () => { copies++; return {}; };
  worker.postMessage = ({id,bitmap}, list) => {
    assert.equal(list[0],bitmap);
    if (bitmap instanceof VideoFrame) transfers++;
    if (transfers === 2 && !copies) worker.onmessage({data:{id,failed:true}});
    else worker.onmessage({data:{id,move:'rock',points:[]}});
  };
  t.after(() => { delete globalThis.VideoFrame; worker.postMessage = post; });
  assert.equal(await hand.detect(c.video,c.controller.signal),'rock');
  assert.equal(copies,0);
  assert.equal(await hand.detect(c.video,c.controller.signal),undefined);
  assert.equal(await hand.detect(c.video,c.controller.signal),'rock');
  assert.deepEqual([copies,transfers],[1,2]);
});

test('single-frame API accepts null; legacy workers lacking points are retired', async t => {
  const c = localCamera(t);
  reading = {move:null,points:null};
  assert.equal(await hand.detect(c.video,c.controller.signal),null);
  reading = {move:'rock'};
  assert.equal(await hand.detect(c.video,c.controller.signal),undefined);
  assert.equal(hand.available(),false);
});

test('video worker restores crop coordinates, reacquires on fast motion and votes once per frame', async t => {
  const hooks = registerHooks({resolve(specifier,context,next) {
    if (specifier.endsWith('/vision_bundle.mjs')) return {shortCircuit:true,
      url:'data:text/javascript,export const {FilesetResolver,HandLandmarker}=globalThis.fixture'};
    return next(specifier, context);
  }});
  t.after(() => hooks.deregister());
  const points = Array.from({length:21},() => ({x:.25,y:.75,z:0}));
  let calls = 0, votes = 0;
  globalThis.fixture = {FilesetResolver:{forVisionTasks(){}},HandLandmarker:{
    createFromOptions:(_,options) => {
      assert.equal(options.runningMode,'VIDEO');
      let last = -1;
      return {detectForVideo:(_,timestamp) => {
        assert.ok(timestamp > last);
        last = timestamp;
        // Warmup, initial detection, then a missed track on the second real frame.
        return {landmarks:++calls === 3 ? [] : [points]};
      }};
    },
  }};
  globalThis.fetch = async () => new Response('mock model');
  globalThis.OffscreenCanvas = class { getContext(){return {drawImage(){},getImageData(){},clearRect(){}};} };
  let message, closed = 0;
  globalThis.self = {postMessage:data => { message = data; if (data.id) votes++; }};
  await import('../robot_view/summit/static/hand-worker.js');
  for (const [width,height,center,expected] of [[800,400,true,[.375,.75]],[400,800,true,[.25,.625]],[800,400,false,[.25,.75]]]) {
    self.onmessage({data:{id:1,bitmap:{width,height,close(){closed++;}},center}});
    assert.deepEqual(message.points[0],expected);
  }
  self.onmessage({data:{id:2,bitmap:{displayWidth:800,displayHeight:400,close(){closed++;}},center:true}});
  assert.deepEqual(message.points[0],[.375,.75]);
  for(const i of [6,10,14,18]) points[i].x=.35;
  points[8].x=.365; // one fingertip slightly past its knuckle
  self.onmessage({data:{id:3,bitmap:{width:800,height:400,close(){closed++;}}}});
  assert.equal(message.looseFist,true);
  assert.equal(message.move,null);
  points[8].x=.46; // extended index finger: pointing, not a relaxed fist
  self.onmessage({data:{id:4,bitmap:{width:800,height:400,close(){closed++;}}}});
  assert.equal(message.looseFist,false);
  assert.equal(message.move,null);
  assert.equal(calls,8);
  assert.equal(votes,6);
  assert.equal(closed,6);
});
