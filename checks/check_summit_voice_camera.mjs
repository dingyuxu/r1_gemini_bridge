// Node 24: exercise the talk controller without audio, camera, network or a browser.
import assert from 'node:assert/strict';
import {registerHooks} from 'node:module';
import test from 'node:test';

const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {
    hidden:true, classList:{toggle(){}}, append(){}, replaceChildren(){},
  });
  return elements.get(id);
}
const sessions = [], moves = [];
let opened = 0, released = 0, swing = false;
globalThis.window = {};
globalThis.document = {createElement:()=>({}),querySelectorAll:()=>[]};
globalThis.fixture = {
  element, recentSwing:()=>swing,
  createLive({onEvent}) {
    const session = {onEvent, hasMic:()=>session.mic, canAddMic:()=>!session.mic,
      async start({microphone}) { session.mic = microphone; return true; },
      sendText:()=>true, stop:()=>onEvent({type:'closed'}),
    };
    sessions.push(session);
    return session;
  },
};
const mocks = {
  './common.js':'export const $=fixture.element, modelStatus=Promise.resolve({}), icon=()=>{}, toast=()=>{}, startupError=()=>{};',
  './live.js':'export const {createLive}=fixture;',
  './game.js':'export function microphoneChanged(){}',
  './rhythm.js':'export const {recentSwing}=fixture;',
  './local-context.js':'export function setupLocation(){} export function showSources(){}',
  './model-list.js':'export function selectedModel(){return {key:"live38",enabled:true,output:"AUDIO"}} export function fillModels(){}',
};
const hooks = registerHooks({resolve(name,ctx,next) {
  if (!Object.hasOwn(mocks,name)) return next(name,ctx);
  return {shortCircuit:true,url:'data:text/javascript,'+encodeURIComponent(mocks[name])};
}});
const {setupTalk,disconnect} = await import('../robot_view/summit/static/talk.js');
hooks.deregister();
setupTalk({
  onActivity:activity=>moves.push(activity.move), onGuess(){},
  onText(text) {
    if (text !== '石头剪刀布') return false;
    moves.push('start');
    return 'start';
  },
  voiceCamera() {
    opened++;
    element('#eyes').srcObject = {};
    return () => { element('#eyes').srcObject = null; released++; };
  },
});
await Promise.resolve();

test('text does not open devices; voice owns its camera through renewal, stop and failure', async () => {
  element('#words').value = '你好';
  await element('#talkForm').onsubmit({preventDefault(){}});
  assert.equal(sessions.at(-1).mic,false);
  assert.equal(opened,0);
  disconnect();
  element('#speak').onclick();
  const first = sessions.at(-1);
  assert.equal(first.mic,true);
  first.onEvent({type:'reconnecting'});
  assert.deepEqual([opened,released],[1,0]);
  element('#speak').onclick();
  assert.deepEqual([opened,released],[1,1]);
  element('#speak').onclick();
  first.onEvent({type:'closed'});
  assert.deepEqual([opened,released],[2,1]);
  sessions.at(-1).onEvent({type:'error',text:'麦克风不可用'});
  sessions.at(-1).onEvent({type:'closed'});
  assert.deepEqual([opened,released],[2,2]);
});

test('a rising fist starts the chant early; later syllables and tool calls do not throw or restart', () => {
  element('#speak').onclick();
  const {onEvent} = sessions.at(-1);
  onEvent({type:'user',text:'石头',partial:true});
  assert.deepEqual(moves,[]);
  swing = true;
  onEvent({type:'user',text:'石头',partial:true});
  assert.deepEqual(moves,['start']);
  onEvent({type:'user',text:'石头剪刀布',finalInput:true});
  onEvent({type:'activity',activity:{kind:'rps',move:'start'}});
  onEvent({type:'turn_end'});
  assert.deepEqual(moves,['start']);
  swing = false;
  onEvent({type:'user',text:'石头剪刀',partial:true});
  assert.deepEqual(moves,['start','start']);
  disconnect();
});
