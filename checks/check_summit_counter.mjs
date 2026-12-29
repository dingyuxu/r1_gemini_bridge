// End-to-end round state with synthetic detections and an explicitly driven draw callback.
import assert from 'node:assert/strict';
import {registerHooks} from 'node:module';
import test from 'node:test';
import {setImmediate} from 'node:timers/promises';

const dom = new Map();
function element(id) {
  if (!dom.has(id)) dom.set(id,{hidden:true,children:[],addEventListener(){},querySelectorAll:() => [],
    prepend(node) { this.children.unshift(node); },replaceChildren(...nodes) { this.children = nodes; }});
  return dom.get(id);
}
globalThis.document = {createElement:() => ({dataset:{},remove(){}})};
const printed = () => element('#roundHistory').children.map(row => row.textContent);
const names = {rock:'石头',scissors:'剪刀',paper:'布'};
let next, observe, reader, options, saved = [], reports = [], serial = 0;
globalThis.roundId = () => ++serial;
const mocks = {
  'common.js':'export const $ = globalThis.element, modelStatus = Promise.resolve({}), sound = ()=>{}, toast = ()=>{};',
  'hand-input.js':'export function warmUp(){}',
  'round-log.js':'export function holdMs(){} export function startLog(){} export function setupLog(){} export function resetPlayer(){}',
  'rhythm.js':'export function startWarmup(){} export function stopWarmup(){} export function followRhythm(...args){return globalThis.observe(...args)}',
  'scoreboard.js':`export function setupScores(){} export const newPlayer=()=>{},currentPlayer=()=>1,roundId=globalThis.roundId;
    export const saveRound = r=>globalThis.saved.push(r); export const outcome=()=> 'losses';`,
};
globalThis.element=element;
globalThis.saved=saved;
globalThis.observe=(_,signal,callback,config)=>new Promise(resolve=>{
  next=resolve; observe=callback; reader=signal; options=config;
});
const hooks = registerHooks({resolve(name,ctx,resolve) {
  const key = name.replace(/^\.\//,'');
  if (Object.hasOwn(mocks,key)) return {shortCircuit:true,url:'data:text/javascript,'+encodeURIComponent(mocks[key])};
  return resolve(name,ctx);
}});
const game = await import('../robot_view/summit/static/game.js');
hooks.deregister();
const video = element('#eyes');
Object.assign(video,{srcObject:{},readyState:3,paused:false});
let hand;
const stage = {playHand(move,signal,ms,draw,height) {
  hand = {move,signal,draw,height};
  return new Promise(resolve => signal.addEventListener('abort',resolve,{once:true}));
}};
const report = text => reports.push(text);

for (const [move,robot] of [['rock','paper'],['paper','scissors'],['scissors','rock']]) {
  test(`camera: ${move} is countered as soon as it is recognized, scores only after draw`,async () => {
    const before = saved.length;
    game.play(stage,'start',report);
    observe({beats:1,height:.9,phase:.33,time:50});
    assert.equal(hand.height(),.9);
    observe({beats:2,height:.12,phase:.67,time:260});
    assert.equal(hand.height(),.12);
    observe({beats:3,height:.15,phase:1,time:550,cue:true});
    assert.equal(hand.move(),undefined);
    assert.equal(hand.height(),0);
    observe({beats:3,height:.4,time:590});
    assert.equal(hand.height(),0);
    assert.equal(saved.length,before);
    next({move,cue:550,source:'镜头识别'});
    await setImmediate();
    assert.equal(hand.move(),robot);
    assert.equal(element('#count').hidden,false,'「布！」 stays up until the robot hand is drawn');
    assert.equal(saved.length,before);
    assert.deepEqual(printed(),[]);
    hand.draw(); hand.draw();
    assert.equal(saved.length,before+1);
    assert.equal(saved.at(-1).robot,robot);
    assert.equal(reports.length,saved.length);
    assert.equal(element('#count').hidden,true);
    assert.equal(printed().length,1);
    assert.match(printed()[0],new RegExp(`^第 1 局　你：${names[move]}　机器人：${names[robot]}　机器人赢　· 镜头识别 · 反应 -?\\d+ ms$`));
    game.leave();
    assert.equal(hand.signal.aborted,true);
    assert.deepEqual(printed(),[],'the next player starts with an empty list');
  });
}

test('preview acknowledges a fist, a light lift and tracking loss without scoring',async () => {
  const before = saved.length;
  game.play(stage,'start',report);
  const caption = element('#lens small');
  observe({ready:true,beats:0,height:.14});
  assert.equal(caption.textContent,'握拳就绪');
  observe({preparing:true,ready:true,beats:0,height:.49});
  assert.equal(caption.textContent,'正在跟手');
  assert.equal(hand.height(),.49);
  assert.equal(element('#count').hidden,true);
  observe({missing:true,ready:false,beats:0,height:.35});
  assert.equal(caption.textContent,'手移回镜头');
  assert.equal(saved.length,before);
  game.leave();
  assert.equal(caption.textContent,'摄像头预览');
});

test('cancelled or unrecognized game never changes the score',async () => {
  const before = saved.length;
  game.play(stage,'start',report);
  const old = hand;
  game.leave();
  next({move:'rock',cue:300});
  await setImmediate();
  old.draw();
  game.play(stage,'start',report);
  const lost = reader;
  next({move:null,cue:300,source:'镜头识别'});
  await setImmediate();
  assert.equal(lost.aborted,true);
  assert.notEqual(reader,lost);
  assert.equal(reader.aborted,false);
  assert.equal(saved.length,before);
  game.leave();
  assert.equal(hand.signal.aborted,true);
});

test('one invitation, three consecutive rounds on the same arm, then stop',async () => {
  const before = saved.length;
  game.play(stage,'start',report);
  const view = hand;
  for (const move of ['paper','scissors','rock']) {
    assert.equal(options.continuous,true);
    const previous = reader;
    observe({beats:3,cue:true,time:600,height:.13});
    next({move,cue:600,source:'镜头识别'});
    await setImmediate();
    assert.ok(hand.move());
    hand.draw(); hand.draw();
    assert.equal(hand,view);
    assert.equal(view.signal.aborted,false);
    assert.notEqual(previous,reader);
    assert.equal(options.freshRound,true);
    assert.equal(hand.move(),undefined);
  }
  assert.equal(new Set(saved.slice(before).map(r=>r.id)).size,3);
  assert.deepEqual(saved.slice(before).map(r=>r.robot),['scissors','rock','paper']);
  assert.deepEqual(printed().map(line => line.split('　·')[0]),[
    '第 3 局　你：石头　机器人：布　机器人赢',
    '第 2 局　你：剪刀　机器人：石头　机器人赢',
    '第 1 局　你：布　机器人：剪刀　机器人赢',
  ]);
  assert.equal(game.intent('不玩了'),'stop');
  game.play(stage,'stop',report);
  assert.ok(view.signal.aborted && reader.aborted);
  assert.equal(game.playing(),false);
  next({move:'rock',cue:400});
  await setImmediate();
  view.draw();
  assert.equal(saved.length,before+3);
});

test('spoken and button throws are printed too, without a reaction time',async () => {
  game.play(stage,'start',report);
  game.play(stage,'paper',report);
  assert.equal(hand.move(),'scissors');
  assert.equal(element('#count').hidden,true);
  hand.draw();
  assert.deepEqual(printed(),['第 1 局　你：布　机器人：剪刀　机器人赢　· 口述出拳']);
  game.leave();
});

test('explicit verbal gesture wins over capture; isolated chant syllable does not', async () => {
  game.play(stage,'start',report);
  assert.equal(game.intent('布'),null);
  assert.equal(game.intent('石头剪刀布'),'start');
  game.play(stage,game.intent('我出剪刀'),report);
  assert.equal(hand.move(),'rock');
  next({move:'rock',cue:400});
  await setImmediate();
  assert.equal(hand.move(),'rock');
  game.leave();
});
