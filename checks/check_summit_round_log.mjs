// node --test checks/check_summit_round_log.mjs (Node 24; synthetic landmarks only).
import assert from 'node:assert/strict';
import {resolveObjectURL} from 'node:buffer';
import {setImmediate} from 'node:timers/promises';
import test from 'node:test';

const day = 86400000;
const points = Array.from({length:21}, (_,i) => [i/25, .5]);
const result = {id:'first', move:'rock', robot:'paper', cue:1000};

async function fixture(t, previous = []) {
  t.mock.timers.enable({apis:['Date','setTimeout'], now:day*2});
  const rows = new Map(previous.map(r => [r.id,r]));
  const corrections = [], recorders = [], streams = [];
  const consent = {checked:true}, handPixels = {checked:true}, summary = {};
  const video = {srcObject:{}, readyState:3, paused:false, videoWidth:960, videoHeight:720};
  const draws = [], egress = [];
  globalThis.fetch = (...args) => { egress.push(args); };
  let dots = 0, clipped = false, paths = 0;
  const ctx = {
    clearRect(){ this.pixels = false; }, fillRect(){ this.pixels = false; }, fillText(){},
    beginPath(){ paths = 0; }, lineTo(){}, moveTo(){}, stroke(){}, arc(){ dots++; }, fill(){},
    save(){}, restore(){ clipped = false; }, clip(){ clipped = true; }, closePath(){ paths++; },
    drawImage(source,...rect){ this.pixels = true; draws.push({source,rect,clipped,paths}); },
  };
  function element(tag) {
    return {tag, children:[], setAttribute(){}, removeAttribute(k){ delete this[k]; }, load(){},
      append(...children){ this.children.push(...children); }, replaceChildren(){ this.children = []; },
      getContext:() => ctx, captureStream(){
        assert.equal(tag,'canvas');
        const track = {stop(){ this.stopped = true; }};
        const stream = {getTracks:() => [track]};
        streams.push(stream);
        return stream;
      }};
  }
  const tools = element('div');
  const pick = tag => tools.children.find(c => c.tag === tag);
  function click(title) { tools.children.find(c => c.textContent === title).onclick(); }
  globalThis.document = {querySelector:s => ({'#logConsent':consent,'#handPixels':handPixels,'#eyes':video,'#logSummary':summary,'#logTools':tools})[s], createElement:element};
  globalThis.window = new EventTarget();
  globalThis.confirm = () => true;
  globalThis.MediaRecorder = class {
    constructor(stream) {
      assert.equal(stream, streams.at(-1));
      this.state = 'inactive';
      this.mimeType = 'video/webm';
      recorders.push(this);
    }
    start() { this.state = 'recording'; }
    stop() {
      assert.equal(this.state, 'recording');
      this.state = 'inactive';
      queueMicrotask(() => {
        this.ondataavailable({data:new Blob(['hand'])});
        this.onstop();
      });
    }
  };
  const db = {
    createObjectStore(){},
    transaction(){
      const tx = new EventTarget();
      tx.abort = () => { tx.aborted = true; };
      tx.objectStore = () => ({
        getAll(){
          const read = {};
          queueMicrotask(() => {
            if (tx.aborted) return;
            read.result = structuredClone([...rows.values()]);
            read.onsuccess();
            tx.oncomplete();
            tx.dispatchEvent(new Event('complete'));
          });
          return read;
        },
        add(row){ assert.ok(!rows.has(row.id)); rows.set(row.id,row); },
        put(row){ rows.set(row.id,row); },
        delete(id){ rows.delete(id); }, clear(){ rows.clear(); },
      });
      return tx;
    },
  };
  globalThis.indexedDB = {open(){
    const request = {result:db};
    queueMicrotask(() => { request.onupgradeneeded(); request.onsuccess(); });
    return request;
  }};
  const api = await import(`../robot_view/summit/static/round-log.js?case=${encodeURIComponent(t.name)}`);
  api.setupLog((...args) => corrections.push(args));
  await setImmediate();
  t.after(api.resetPlayer);
  function opt(checked=true) { consent.checked = checked; consent.onchange(); }
  function capture(ms=300) {
    const log = api.startLog();
    for (const time of [970, 1000+ms-50, 1000+ms]) {
      log.sample({points, move:'paper', time, beats:3, cue:time >= 1000});
    }
    return log;
  }
  function pixels(checked=true) { handPixels.checked = checked; handPixels.onchange(); }
  return {...api, rows, db, consent, summary, opt, capture, tools, click, pick, corrections, recorders, streams,
    dots:() => dots, handPixels, video, pixels, draws, ctx, egress};
}

test('explicit opt-in; no recording by default, on cancellation, or on a later player', async t => {
  const f = await fixture(t);
  assert.equal(f.consent.checked,false);
  assert.equal(f.startLog(),null);
  f.consent.checked = true; // Simulated browser form restoration is not fresh consent.
  assert.equal(f.startLog(),null);
  assert.equal(f.recorders.length,0);
  f.opt();
  const abandoned = f.capture();
  abandoned.cancel(); abandoned.finish(result);
  const lost = f.startLog();
  lost.sample({time:1000,move:'rock',points:null});
  lost.finish(result);
  f.capture().finish(result);
  f.opt(false); // Encoding still queued.
  f.opt();
  f.capture().finish(result);
  await Promise.resolve(); // DB transaction queued.
  f.resetPlayer();
  await setImmediate();
  assert.equal(f.rows.size,0);
  assert.equal(f.startLog(),null);
  assert.ok(f.streams.every(s => s.getTracks()[0].stopped));
  f.opt();
  f.capture();
  t.mock.timers.tick(22000);
  assert.equal(f.recorders.at(-1).state,'inactive');
  window.dispatchEvent(new Event('pagehide'));
  assert.equal(f.startLog(),null);
});

test('only a second opt-in and fresh valid landmarks allow a clipped camera draw', async t => {
  const f = await fixture(t);
  const palm = [[.5,.7]];
  for (const x of [.39,.43,.5,.55,.6]) {
    for (const y of [.54,.48,.42,.36]) palm.push([x,y]);
  }
  const frame = (log, pts=palm, age=0) => log.sample({points:pts,move:'paper',time:performance.now()-age,beats:3});
  assert.equal(f.handPixels.disabled,true);
  assert.equal(f.handPixels.checked,false);
  f.pixels();
  assert.equal(f.startLog(),null);
  f.opt();
  assert.equal(f.handPixels.disabled,false);
  assert.equal(f.handPixels.checked,false);
  const skeleton = f.startLog();
  frame(skeleton);
  f.pixels();
  frame(skeleton); // No escalation in an ongoing round.
  skeleton.cancel();
  const log = f.startLog();
  frame(log,null);
  frame(log,palm.slice(1));
  frame(log,points);
  frame(log,palm,500);
  frame(log,[[.5,-.1],...palm.slice(1)]);
  frame(log,[[NaN,.7],...palm.slice(1)]);
  assert.equal(f.draws.length,0);
  frame(log);
  assert.equal(f.draws.length,1);
  const {source,rect,clipped,paths} = f.draws[0];
  assert.equal(source,f.video);
  assert.equal(clipped,true);
  assert.equal(paths,16); // Palm polygon and 15 finger capsules, never just a box.
  assert.equal(rect.length,8);
  assert.ok(rect[2]<source.videoWidth && rect[3]<source.videoHeight);
  assert.equal(f.ctx.pixels,true);
  frame(log,null);
  assert.equal(f.ctx.pixels,false);
  assert.equal(f.draws.length,1);
  log.finish(result);
  await setImmediate();
  assert.equal(f.rows.get(result.id).masked,true);
  const next = f.startLog();
  frame(next);
  f.pixels(false);
  assert.equal(f.recorders.at(-1).state,'inactive');
  assert.equal(f.ctx.pixels,false);
  next.finish({...result,id:'revoked'});
  f.pixels();
  const interrupted = f.startLog();
  frame(interrupted);
  interrupted.finish({...result,id:'interrupted'});
  f.opt(false);
  assert.equal(f.handPixels.checked,false);
  assert.equal(f.handPixels.disabled,true);
  f.opt(); f.pixels(); f.resetPlayer();
  assert.equal(f.handPixels.checked,false);
  assert.equal(f.handPixels.disabled,true);
  await setImmediate();
  assert.equal(f.rows.size,1);
  assert.deepEqual(f.egress,[]);
});

test('only manual labels calibrate stable detections; edits replace evidence, not duplicate it', async t => {
  const f = await fixture(t);
  f.opt();
  const log = f.capture(320);
  log.finish(result); log.finish(result);
  await setImmediate();
  assert.equal(f.rows.size,1);
  assert.equal(f.dots(),63);
  const saved = f.rows.get('first');
  assert.equal(saved.clip.type,'video/webm');
  assert.deepEqual(saved.samples,[{ms:-30,move:'paper'},{ms:270,move:'paper'},{ms:320,move:'paper'}]);
  assert.equal(f.pick('video').src,f.pick('a').href);
  assert.equal(f.holdMs(),undefined);
  f.click('我出石头');
  await setImmediate();
  assert.equal(f.holdMs(),undefined);
  f.click('我出布');
  await setImmediate();
  assert.deepEqual(f.corrections,[['first','rock'],['first','paper']]);
  assert.equal(f.holdMs(),320);
  for (const [id,ms] of [['slow',750],['fast',80]]) {
    t.mock.timers.tick(1);
    f.capture(ms).finish({...result,id});
    await setImmediate();
    f.click('我出布');
    await setImmediate();
  }
  assert.equal(f.holdMs(),Math.round((320+600+120)/3));
  const picker = f.pick('select');
  picker.value = 'first'; picker.onchange();
  f.click('我出剪刀');
  await setImmediate();
  assert.equal(f.holdMs(),360);
  const url = f.pick('video').src;
  f.resetPlayer();
  assert.equal(f.holdMs(),undefined);
  assert.equal(f.pick('video'),undefined);
  assert.equal(resolveObjectURL(url),undefined);
  f.opt();
  assert.equal(f.pick('video'),undefined);
  assert.equal(f.holdMs(),360);
  f.click('清除全部本机记录与校准');
  await setImmediate();
  assert.equal(f.rows.size,0);
  assert.equal(f.startLog(),null);
  f.opt();
  assert.equal(f.holdMs(),undefined);
});

test('retention prunes old clips at load, on insertion and while idle', async t => {
  const prior = Array.from({length:53}, (_,i) => ({id:`prev-${i}`,created:day+i}));
  const f = await fixture(t,prior);
  assert.equal(f.rows.size,50);
  assert.ok(!f.rows.has('prev-2'));
  assert.equal(f.pick('video'),undefined);
  f.opt();
  f.capture().finish(result);
  await setImmediate();
  assert.equal(f.rows.size,50);
  assert.ok(!f.rows.has('prev-3'));
  t.mock.timers.tick(day);
  await setImmediate();
  assert.equal(f.rows.size,0);
  assert.equal(f.pick('video'),undefined);
});

test('pre-cue detections, gaps, and tracking loss never supply timing evidence', async t => {
  const f = await fixture(t);
  f.opt();
  const log = f.startLog();
  for (const time of [850,940,1110,1150,1190,1650]) {
    log.sample({points:time === 1150 ? null : points,move:'rock',time,beats:3,cue:time >= result.cue});
  }
  log.finish(result);
  await setImmediate();
  f.click('我出石头');
  await setImmediate();
  assert.equal(f.holdMs(),undefined);
  assert.equal(f.rows.get('first').label,'rock');
  const capture = f.capture();
  f.recorders.at(-1).onerror();
  capture.finish({...result,id:'failed'});
  await setImmediate();
  assert.equal(f.rows.size,1);
  assert.equal(f.startLog(),null);
});

test('unsupported recorder or storage failures never fall back to camera capture', async t => {
  const f = await fixture(t);
  f.opt();
  globalThis.MediaRecorder = undefined;
  assert.equal(f.startLog(),null);
  assert.equal(f.consent.disabled,true);
  assert.ok(f.streams.every(s => s.getTracks()[0].stopped));
  await setImmediate();
  assert.equal(f.rows.size,0);
  f.db.transaction = () => { throw new Error('closed'); };
  f.click('清除全部本机记录与校准');
  assert.match(f.summary.textContent,/不可用/);
});
