// Node 24: no browser, network, keys or cloud credentials.
import assert from 'node:assert/strict';
import test from 'node:test';

async function fixture(provider, last, live1Enabled = true, search = '') {
  globalThis.location = {search};
  const options = [];
  const selector = {
    replaceChildren(){ options.length = 0; }, append(option){ options.push(option); },
    addEventListener(_,callback){ this.change = callback; },
  };
  globalThis.document = {querySelector:()=>selector};
  globalThis.Option = class { constructor(text,value){ Object.assign(this,{text,value}); } };
  globalThis.sessionStorage = {getItem:()=>last,setItem:(_,value)=>{last=value;},removeItem:()=>{last=undefined;}};
  // Simulate a new page load, not the cached module holding the previous DOM.
  const models = await import(`../robot_view/summit/static/model-list.js?case=${provider}-${live1Enabled}-${last}-${encodeURIComponent(search)}`);
  models.fillModels({provider,streams:[
    {key:'live1',model:'gemini-live-1',enabled:live1Enabled,location:'global',reason:live1Enabled?'':'区域不可用'},
    {key:'live38',model:'gemini-3.8-live',enabled:true},
    {key:'er2',model:'gemini-robotics-er-2-streaming-preview',enabled:true},
  ]});
  return {selector,options,models,stored:()=>last};
}

test('Vertex: Live 1 is selectable without displacing the 3.8 Live default',async () => {
  const {selector,options,models,stored} = await fixture('vertex');
  assert.equal(selector.value,'live38');
  assert.deepEqual(options.map(o=>o.disabled),[false,false,false]);
  assert.equal(options[0].title,'gemini-live-1 · global');
  selector.value = 'live1';
  selector.change();
  assert.equal(stored(),'live1');
  assert.equal(models.selectedModel().model,'gemini-live-1');
  assert.equal((await fixture('vertex',stored())).selector.value,'live1');
});

test('demo entry locks the exact model or reports it unavailable, ignoring stale preferences', async () => {
  for (const enabled of [true,false]) {
    const {selector,models,stored} = await fixture('vertex','live38',enabled,'?model=live1');
    assert.equal(selector.value,'live1');
    assert.equal(selector.disabled,true);
    assert.equal(models.selectedModel().model,'gemini-live-1');
    assert.equal(models.selectedModel().enabled,enabled);
    assert.equal(models.selectedModel().demoOnly,true);
    assert.equal(stored(),'live38');
  }
});

test('invalid configuration still blocks selection; Developer API default stays Live 1',async () => {
  const {selector,options,stored} = await fixture('vertex','live1',false);
  assert.equal(stored(),undefined);
  assert.equal(options[0].text,'Live 1（未配置）');
  assert.equal(selector.value,'live38');
  assert.equal(options[0].disabled,true);
  assert.equal(options[0].title,'区域不可用');
  assert.equal((await fixture('apikey')).selector.value,'live1');
});
