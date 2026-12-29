// node --test checks/check_summit_renewal.mjs (Node 24, no browser, network or devices).
import assert from 'node:assert/strict';
import { setImmediate } from 'node:timers/promises';
import test from 'node:test';

globalThis.fetch = async () => Response.json({});
globalThis.location = new URL('https://booth.example/#sim');
const { createLive } = await import('../robot_view/summit/static/live.js');

async function fixture(t, microphone = true, model = 'live38', defer = false, soundCheck = false) {
  t.mock.timers.enable({apis:['setTimeout','setInterval']});
  const sockets = [], events = [], encoders = [];
  const stats = {contexts:0, mic:0, stopped:0, playbackStops:0, closed:0};
  const stream = {getVideoTracks:() => [{enabled:true, readyState:'live'}]};
  const video = {srcObject:stream, videoWidth:8, videoHeight:8, readyState:2};
  const track = {stop(){ stats.stopped++; }};
  const port = {close(){}};
  globalThis.document = {createElement:() => ({
    getContext:() => ({drawImage(){}}),
    toBlob(done){ encoders.push(done); },
  })};
  globalThis.WebSocket = class {
    static OPEN = 1;
    readyState = 1;
    bufferedAmount = 0;
    sent = [];
    constructor(url) { this.url = String(url); sockets.push(this); }
    send(value) { assert.equal(this.readyState,1); this.sent.push(value); }
    close() { this.readyState = 3; }
    event(type, fields = {}) { this.onmessage({data:JSON.stringify({type,...fields})}); }
    async ready() {
      this.event('ready',model === 'live1' ? {model:'gemini-live-1'} : {});
      if (video.srcObject) encoders.pop()(new Blob(['jpeg']));
      await setImmediate();
    }
  };
  globalThis.AudioContext = class {
    currentTime = 1;
    audioWorklet = {addModule:async () => {}};
    constructor(){ stats.contexts++; }
    async resume() {}
    async close() { stats.closed++; }
    createGain() { return {gain:{},connect(){},disconnect(){}}; }
    createMediaStreamSource() { return {connect(){},disconnect(){}}; }
    createBuffer() { return {duration:.1,getChannelData:() => new Float32Array(2)}; }
    createBufferSource() { return {connect(){},start(){},disconnect(){},stop(){stats.playbackStops++;}}; }
  };
  globalThis.window = globalThis;
  globalThis.AudioWorkletNode = class { port = port; connect(){} disconnect(){} };
  navigator.mediaDevices = {getUserMedia:async () => {
    stats.mic++;
    return {getAudioTracks:() => [track], getTracks:() => [track]};
  }};
  const client = createLive({model, soundCheck, video:soundCheck ? null : video,
    localContext:soundCheck ? null : () => ({mode:'booth',offset:480}),
    onEvent:event => events.push(event)});
  t.after(() => client.stop());
  const started = client.start({microphone});
  await setImmediate();
  if (defer) return {client,started,stats,events,sockets,encoders,video};
  await sockets[0].ready();
  assert.equal(await started,true);
  return {client,stats,events,sockets,encoders,port,video};
}

test('rejected Live 1 handshake never starts devices or resends to a different model', async t => {
  const {started,stats,events,sockets,encoders} = await fixture(t,true,'live1',true);
  assert.equal(sockets[0].url,'wss://booth.example/ws/live?model=live1');
  sockets[0].event('error',{text:'[WS 1008] 当前端点找不到 Live 1'});
  assert.equal(await started,false);
  assert.equal(stats.mic,0);
  assert.ok(!events.some(e=>e.type==='activate_camera'));
  assert.equal(encoders.length,0);
  assert.equal(sockets.length,1);
  assert.deepEqual(sockets[0].sent,[]);
});

test('wrong backend model is rejected before media or user input',async t => {
  const {started,stats,events,sockets} = await fixture(t,true,'live1',true);
  sockets[0].event('ready',{model:'gemini-3.8-live'});
  assert.equal(await started,false);
  assert.equal(stats.mic,0);
  assert.equal(sockets[0].sent.length,0);
  assert.equal(events.at(-2).type,'error');
});

test('Live 1 sound check sends one text only and requires audio, not a transcript', async t => {
  const {client,started,stats,events,sockets} = await fixture(t,false,'live1',true,true);
  const socket = sockets[0];
  socket.event('ready',{model:'gemini-live-1'});
  assert.equal(await started,true);
  assert.equal(client.canAddMic(),false);
  assert.equal(stats.mic,0);
  assert.equal(socket.sent.length,1);
  assert.match(socket.sent[0],/普通话/);
  socket.event('transcript',{role:'assistant',text:'你好',finished:true});
  socket.event('turn_end');
  assert.ok(!events.some(e=>e.type==='native_audio'));
  assert.match(events.at(-2).text,/未返回原生音频/);
});

test('Live 1 native audio marker occurs only on valid frames after setup', async t => {
  const {started,events,sockets} = await fixture(t,false,'live1',true,true);
  const socket=sockets[0];
  socket.onmessage({data:new ArrayBuffer(4)});
  socket.event('ready',{model:'gemini-live-1'});
  assert.equal(await started,true);
  socket.onmessage({data:new ArrayBuffer(3)});
  assert.ok(!events.some(e=>e.type==='native_audio'));
  socket.onmessage({data:new ArrayBuffer(4)});
  socket.onmessage({data:new ArrayBuffer(4)});
  assert.equal(events.filter(e=>e.type==='native_audio').length,1);
});

test('Live 1 starts devices once after acceptance and reuses them on renewal', async t => {
  const {client,started,stats,events,sockets,video} = await fixture(t,true,'live1',true);
  video.srcObject = null;
  assert.equal(stats.mic,0);
  await sockets[0].ready();
  assert.equal(await started,true);
  assert.equal(client.hasMic(),true);
  sockets[0].event('go_away');
  sockets[0].event('turn_end');
  await sockets[1].ready();
  assert.equal(events.filter(e=>e.type==='activate_camera').length,1);
  assert.equal(stats.mic,1);
  assert.equal(sockets.length,2);
  client.stop();
  assert.equal(stats.stopped,1);
});

test('turn boundary preserves media and sends only new inputs on the new link', async t => {
  const {client,stats,events,sockets,encoders,port} = await fixture(t);
  const [old] = sockets;
  const lateClose = old.onclose, lateMessage = old.onmessage;
  old.onmessage({data:new ArrayBuffer(4)});
  client.sendText('上轮指令');
  old.event('activity',{activity:{kind:'desk',id:1}});
  const receipt = events.at(-1).taskStatus;
  t.mock.timers.tick(1000); // An old JPEG is still encoding when the session switches.
  old.event('go_away',{time_left:'30s'});
  old.event('go_away',{time_left:'29s'});
  old.event('transcript',{role:'assistant',text:'最后一段'});
  assert.equal(sockets.length,1);
  old.event('turn_end');
  assert.equal(events.find(e => e.type==='assistant' && !e.partial).text,'最后一段');
  assert.equal(old.readyState,3);
  lateClose();
  lateMessage({data:JSON.stringify({type:'error',text:'过期事件'})});
  assert.equal(sockets.length,2);
  const next = sockets[1];
  assert.equal(next.url,'wss://booth.example/ws/live?model=live38');
  const pcm = new ArrayBuffer(1281);
  port.onmessage({data:pcm});
  assert.equal(client.sendText('下一句'),true);
  assert.equal(next.sent.length,0);
  await next.ready();
  encoders.shift()(new Blob(['obsolete']));
  await setImmediate();
  receipt(1,'completed');
  assert.equal(await next.sent[0].text(),'L{"mode":"booth","offset":480}');
  assert.equal(await next.sent[1].text(),'Vjpeg');
  assert.deepEqual(next.sent.slice(2),[pcm,'下一句']);
  assert.equal(events.filter(e => e.typed && e.text === '下一句').length,1);
  assert.deepEqual(stats,{contexts:1,mic:1,stopped:0,playbackStops:0,closed:0});
  assert.ok(!events.some(e => ['closed','error'].includes(e.type)));
  t.mock.timers.tick(1000);
  assert.equal(encoders.length,1);
  client.stop();
  assert.deepEqual(stats,{contexts:1,mic:1,stopped:1,playbackStops:1,closed:1});
});

test('idle expiry, error/close race and subsequent expiry renew exactly once each', async t => {
  const {client,events,sockets,stats,video} = await fixture(t,false);
  video.srcObject = null;
  for (let i=0; i<3; i++) {
    const socket = sockets[i], close = socket.onclose;
    socket.event('go_away',{time_left:null});
    if (i===0) socket.onerror();
    close();
    assert.equal(sockets.length,i+2);
    await sockets[i+1].ready();
    assert.ok(client.canAddMic());
    assert.equal(sockets[i+1].sent.length,1);
  }
  assert.equal(stats.mic,0);
  assert.equal(stats.contexts,1);
  assert.ok(!events.some(e => ['error','closed'].includes(e.type)));
  await client.addMic();
  assert.equal(stats.mic,1);
});

test('manual stop cancels a pending handoff and ignores stale callbacks', async t => {
  const {client,events,sockets,stats} = await fixture(t);
  sockets[0].event('go_away');
  sockets[0].onclose();
  const stale = sockets[1].onclose;
  client.stop();
  stale();
  t.mock.timers.tick(30000);
  assert.equal(sockets.length,2);
  assert.equal(stats.stopped,1);
  assert.deepEqual(events.slice(-1).map(e => e.type),['closed']);
  assert.ok(!events.some(e => e.type==='error'));
});

test('failed replacement times out once and returns unsent draft, no retry loop', async t => {
  const {client,events,sockets,stats,port} = await fixture(t);
  sockets[0].event('go_away');
  sockets[0].event('turn_end');
  client.sendText('下一句');
  for (let i=0;i<100;i++) port.onmessage({data:new ArrayBuffer(1281)});
  t.mock.timers.tick(60000);
  assert.equal(sockets.length,2);
  assert.equal(stats.stopped,1);
  assert.deepEqual(events.slice(-2).map(e=>e.type),['error','closed']);
  assert.match(events.at(-2).text,/续连失败/);
  assert.equal(events.at(-2).draft,'下一句');
});

test('unannounced disconnection is not silently retried', async t => {
  const {events,sockets} = await fixture(t);
  sockets[0].onclose();
  assert.equal(sockets.length,1);
  assert.deepEqual(events.slice(-2).map(e=>e.type),['error','closed']);
});
