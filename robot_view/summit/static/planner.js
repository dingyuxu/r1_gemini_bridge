import { $, icon, sound, toast, jpeg, submitFrame, modelStatus } from './common.js';
import { fillModels, shortName } from './model-list.js';
import { setupSource, setOriginal, setPhoto, showPoint } from './source.js';

const task = $('#task'), selector = $('#planModel'), steps = $('#steps'), empty = $('#empty');
const labels = {pen:'把笔放到本子上', eraser:'把橡皮放到本子上'};
const recordings = new Map();
let world, initial, layout, active = false, custom = false, request;
let plan = [], timeline = null, current = 0, elapsed = 0, raf = 0, sample = null;
let generation = 0, preparing = false, completed = false;

// 仅这两个任务有经验证的预计算轨迹。别把照片中的同名物体套到固定场景上。
export function sampleFor(text) {
  const match = /^(?:请|请你|帮我|请帮我|麻烦你|请你帮我)?(?:把|将)(?:这支|这块|那支|那块|一支|一块)?(蓝色笔|笔|粉色橡皮|橡皮擦|橡皮)放(?:到|在|上)(?:这个|这本|黄色)?(?:笔记本|本子)(?:的封面)?上(?:面)?$/.exec(text.replace(/[，。！？、\s,.!?]/g,''));
  if (match) return match[1].includes('橡皮') ? 'eraser' : 'pen';
  return null;
}

function example(item) {
  const eraser = item === 'eraser', target = eraser ? '粉色橡皮' : '蓝色笔';
  const source = eraser ? [704, 294] : [410, 269], dest = [505, 637];
  return [
    {action:'detect', target, description:eraser ? '定位橡皮中心' : '定位蓝色笔的笔杆', point:source},
    {action:'pick', target, description:`夹起${target}`, point:source},
    {action:'detect', target:'黄色笔记本', description:'定位笔记本封面中心', point:dest},
    {action:'place', target:'笔记本封面', description:`将${target}放在封面上`, point:dest},
    {action:'verify', target:`${target}在本子上`, description:`检查${target}是否放稳`, point:dest},
    {action:'stow', target:'', description:'收回机械臂，回到待命姿态'},
  ];
}
const command = step => `${step.action}(${step.target ? JSON.stringify(step.target) : ''})`;
const duration = () => timeline?.frames.at(-1).t ?? plan.length*2.2;

function controls() {
  const disabled = !plan.length || preparing || !world;
  $('#prev').disabled = disabled || current === 0;
  $('#next').disabled = disabled || current === plan.length-1;
  $('#rewind').disabled = $('#play').disabled = $('#seek').disabled = disabled;
  $('#copy').disabled = !plan.length;
  icon($('#play'), raf ? 'pause' : 'play');
  $('#play span').textContent = preparing ? '计算轨迹…' : raf ? '暂停' : completed ? '重新播放' : elapsed ? '继续播放' : timeline ? '运行仿真' : '逐步播放';
  $('#progress').textContent = plan.length ? `${current+1} / ${plan.length}` : '';
}

function targetId(step) {
  if (!step || step.action === 'stow') return null;
  if (sample) return current < 2 || current === 4 ? sample : 'book';
  if (!custom) {
    if (step.target.includes('本')) return 'book';
    if (step.target.includes('橡皮')) return 'eraser';
    if (step.target.includes('笔')) return 'pen';
    return null;
  }
  const match = layout.objects.find(o => step.target.includes(o.label));
  if (match || !step.point) return match?.id;
  const distance = obj => Math.hypot(obj.point[0]-step.point[0],obj.point[1]-step.point[1]);
  const nearest = [...layout.objects].sort((a,b) => distance(a)-distance(b))[0];
  return nearest && distance(nearest) < 200 ? nearest.id : null;
}

function highlight() {
  const step = plan[current];
  showPoint(step);
  steps.querySelector('[aria-current]')?.removeAttribute('aria-current');
  if (step) {
    const button = steps.children[current].firstElementChild;
    button.setAttribute('aria-current', 'step');
    const track = $('.track');
    const row = button.getBoundingClientRect(), box = track.getBoundingClientRect();
    if (row.bottom > box.bottom) track.scrollTop += row.bottom - box.bottom;
    else if (row.top < box.top) track.scrollTop += row.top - box.top;
  }
  if (active) world?.mark(targetId(step));
}

function update(seconds, refresh = false) {
  elapsed = Math.max(0, Math.min(duration(), seconds));
  completed = !!plan.length && elapsed >= duration();
  let index = Math.min(plan.length-1, Math.floor(elapsed / 2.2));
  if (timeline) {
    const frames = timeline.frames;
    let lo=0, hi=frames.length;
    while (lo+1 < hi) {
      const mid = (lo+hi) >> 1;
      if (frames[mid].t <= elapsed) lo=mid; else hi=mid;
    }
    const frame = frames[lo];
    index = frame.step;
    if (active) world.replay(frame);
  }
  if (index !== current || refresh) {
    if (index !== current && raf) sound([520+index*35]);
    current = Math.max(0,index);
    highlight();
    controls();
  }
  $('#seek').value = duration() ? Math.round(elapsed/duration()*1000) : 0;
  if (active) {
    $('#clock').textContent = duration() ? `${elapsed.toFixed(1)} / ${duration().toFixed(1)} s` : '';
    $('#moving').textContent = timeline && completed ? (timeline.verified ? '已验证 · 物体在封面上静止' : '未通过放置检查')
      : preparing ? '正在计算桌面动作' : plan.length ? `${timeline ? '仿真回放' : '指令预览'} · ${plan[current].description}`
        : custom ? '估算桌面 · 非实测尺寸' : '示例桌面';
    $('#moving').classList.toggle('verified', !!(timeline?.verified && completed));
  }
}
function pause() { cancelAnimationFrame(raf); raf=0; controls(); }
function select(index) {
  if (preparing || !plan[index]) return;
  pause();
  // 单步定位在该段动作结束时，便于查看抬起和松手后的状态。
  const frame = timeline?.frames.findLast(f => f.step === index);
  update(frame?.t ?? index*2.2, true);
}
function toggle() {
  if (raf) return pause();
  if (!plan.length || !active || preparing || !world) return;
  if (completed) update(0, true);
  const offset = performance.now()/1000 - elapsed;
  function tick(now) {
    update(now/1000 - offset);
    if (completed) pause(); else raf = requestAnimationFrame(tick);
  }
  raf = requestAnimationFrame(tick);
  controls();
}

function buildSteps(items, origin, text) {
  plan = items;
  current = elapsed = 0;
  timeline = null; completed = false;
  $('#origin').textContent = origin;
  steps.replaceChildren(); steps.hidden = !plan.length;
  empty.hidden = !!plan.length;
  $('#empty span').textContent = text || '';
  $('#restore').hidden = !!request;
  items.forEach((step, i) => {
    const li = document.createElement('li'), button = document.createElement('button');
    const num = document.createElement('b'), label = document.createElement('span'), code = document.createElement('code');
    num.textContent = i+1; label.textContent = step.description; code.textContent = command(step);
    label.append(code); button.append(num, label); button.onclick = () => select(i);
    li.append(button); steps.append(li);
  });
}
async function getTrajectory(item) {
  if (recordings.has(item)) return recordings.get(item);
  const res = await fetch(`/api/sim/rollout/${item}`);
  if (!res.ok) throw new Error('轨迹计算失败');
  const data = await res.json();
  if (data.frames.length < 6 || !data.verified) throw new Error('未通过放置检查');
  recordings.set(item,data);
  return data;
}
async function render(items, origin, text='', item=null) {
  const version = ++generation;
  pause();
  sample = item;
  preparing = !!item;
  buildSteps(items,origin,text);
  if (active && world) { world.replay(null); world.layout(layout); }
  update(0, true);
  if (!item) return;
  try {
    const data = await getTrajectory(item);
    if (generation !== version) return;
    timeline = data;
  } catch {
    if (generation !== version) return;
    $('#origin').textContent = '物理仿真不可用 · 仅步骤';
  }
  preparing = false;
  update(0,true);
}

function busy(on) {
  $('#generate span').textContent = on ? '取消' : selector.value === 'local' ? '载入任务' : '生成指令';
  selector.disabled = task.disabled = $('#snap').disabled = $('#upload').disabled = $('#showSource').disabled = on;
  icon($('#generate'), on ? 'close' : 'spark');
}
function cancel() { request?.abort(); request=null; busy(false); }
function privacy() {
  $('#privacy').textContent = selector.value === 'local' ? (custom ? '相机桌面为近似布局，不执行未知物体的抓取。' : '简化抓取绑定 · 松手后由 MuJoCo 计算接触')
    : '生成时将原图和任务发送给所选模型。自定义场景只预览步骤。';
}
function loadSample(item) {
  cancel();
  custom = false;
  setOriginal(); layout = initial;
  task.value = labels[item];
  $('#example').ariaPressed = 'true';
  $('#showSource').textContent = '查看原图';
  privacy();
  return render(example(item),'本地示例','',item);
}

async function localLayout(items, signal) {
  if (!items.length) return {table:initial.table, objects:[], poses:{}};
  const res = await fetch('/api/sim/layout', {method:'POST',signal, headers:{'Content-Type':'application/json'},body:JSON.stringify({items})});
  const result = await res.json();
  if (!res.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '物体位置无效，请重新标注');
  return result;
}
async function loadCustom(blob, items=[], goal='') {
  cancel();
  custom = true;
  setPhoto(blob,items);
  task.value = goal;
  $('#example').ariaPressed = 'false';
  $('#showSource').textContent = '标注原图';
  privacy();
  layout = {table:initial.table,objects:[],poses:{}};
  await render([], '相机 / 图片', '从上方拍摄桌面。点击「标注原图」手动摆放物品，或输入任务让模型识别。');
  if (items.length) await arrange(items);
}
async function arrange(items) {
  const version = ++generation;
  const result = await localLayout(items);
  if (version !== generation || !active) return;
  layout = result;
  world.layout(layout); highlight();
  if (!plan.length) $('#empty span').textContent = `已模拟 ${layout.objects.length} 件物品。输入任务并选择在线模型生成规划。`;
}

async function generate(e) {
  e.preventDefault();
  if (request) { cancel(); return render([], '已取消','已停止等待，可以重新生成'); }
  const goal = task.value.trim();
  if (!goal) return toast('请输入任务');
  const model = selector.value;
  const item = !custom && sampleFor(goal);
  if (model === 'local') {
    if (!item) return render([], '本地示例', '内置桌面支持「把笔放到本子上」和「把橡皮放到本子上」。自定义任务请选在线模型。');
    return loadSample(item);
  }
  const job = request = new AbortController();
  busy(true);
  const label = shortName(model);
  render([],`${label} 规划中`,'正在分析场景及操作步骤…');
  try {
    const image = $('#desk');
    await image.decode();
    const data = await submitFrame(`/api/plan?model=${model}&task=${encodeURIComponent(goal)}`,await jpeg(image),job.signal);
    if (job.signal.aborted) return;
    if (custom && data.objects?.length) {
      try {
        layout = await localLayout(data.objects,job.signal);
        setPhoto(null,data.objects);
      } catch (err) { if (!job.signal.aborted) toast(err.message); }
    }
    if (job.signal.aborted) return;
    cancel();
    const actions = data.steps.map(step => step.action).join(',');
    const matches = item && actions === 'detect,pick,detect,place,verify,stow'
      && data.steps[1].target.includes(item==='pen' ? '笔' : '橡皮') && data.steps[3].target.includes('本');
    render(data.steps, `${label} 生成${matches ? ' · 本地轨迹' : ''}`, data.notice, matches ? item : null);
  } catch (err) {
    if (job.signal.aborted) return;
    cancel(); render([], '生成失败', err instanceof TypeError ? '请检查展台服务' : err.message);
  }
}

setupSource({pause, loadCustom, arrange});
$('#example').onclick = $('#restore').onclick = () => loadSample('pen');
task.oninput = () => render([], '新任务','确认桌面和任务后生成指令');
$('#request').onsubmit = generate;
$('#prev').onclick = () => select(current-1);
$('#next').onclick = () => select(current+1);
$('#play').onclick = toggle;
$('#rewind').onclick = () => { pause(); update(0,true); };
$('#seek').oninput = e => { pause(); update(Number(e.target.value)/1000*duration(), true); };
$('#copy').onclick = async () => {
  try {
    const lines = plan.map((step,i) => `${i+1}. ${command(step)} — ${step.description}`);
    await navigator.clipboard.writeText([`${task.value} · ${$('#origin').textContent}`, ...lines].join('\n'));
    toast('已复制全部指令');
  } catch { toast('无法访问剪贴板'); }
};
modelStatus.then(status => {
  fillModels(selector, status, {er2:true, local:true, initial:'local'});
  selector.onchange = () => { privacy(); if (!request) busy(false); };
  selector.onchange();
}).catch(() => toast('模型配置不可用，可用本地示例'));

export function enter(stage, original, payload) {
  active = true; world = stage; initial = original;
  world.tableView();
  if (payload?.blob) return loadCustom(payload.blob, payload.items, payload.goal);
  if (payload?.item) return loadSample(payload.item);
  if (payload?.goal) {
    task.value = payload.goal;
    if (!layout) { setOriginal(); layout = initial; }
    return render([], '新任务', '请确认画面和所选模型，然后生成指令');
  }
  if (!layout) return loadSample('pen');
  world.layout(layout); update(elapsed,true);
}
export function leave() {
  active = false; pause();
  $('#sourceDialog').close();
  if (request) { cancel(); render([], '已取消','可以重新生成'); }
  world?.mark(null); world?.replay(null);
  if (world && layout && !completed) world.layout(layout);
}
export function shortcut(e) {
  if (e.code === 'Escape') pause();
  if (!plan.length || preparing) return;
  if (e.code === 'Space') { e.preventDefault(); toggle(); }
  if (e.code === 'ArrowLeft') select(current-1);
  if (e.code === 'ArrowRight') select(current+1);
}
