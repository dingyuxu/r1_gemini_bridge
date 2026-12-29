// Only the virtual scene's known primitives are executable. Step labels are inert text.
import { $ } from './common.js';

const transfer = 'locate grasp lift carry lower release stow';
const operations = {floor:transfer, table:transfer, show:'locate grasp lift show replace'};
let current;

export function stopDeskTask() {
  current?.abort();
  current = null;
}

export function runDeskTask(plan, world, message, setMotion, report = () => {}) {
  const {id, item, destination, steps} = plan;
  if (!Object.hasOwn(operations,destination) || steps.map(s => s.op).join(' ') !== operations[destination]) {
    message('error','动作计划不完整，未启动仿真。');
    report(id,'failed');
    return;
  }
  stopDeskTask();
  const job = current = new AbortController();
  const bubble = document.createElement('section');
  bubble.className = 'desk-task';
  $('#taskDock').append(bubble);
  const heading = document.createElement('strong'), status = document.createElement('span');
  heading.textContent = plan.goal;
  const rows = steps.map(({label},i) => {
    const row = document.createElement('span');
    row.textContent = `${i+1}. ${label}`;
    return row;
  });
  const button = document.createElement('button');
  bubble.append(heading,...rows,status,button);
  function archive() {
    bubble.remove();
    message('history', `${plan.goal} · ${status.textContent}`);
  }
  let started = false;
  function update(text, index = -1) {
    status.textContent = text;
    rows.forEach((row,i) => {
      row.classList.toggle('done',i < index);
      if (i === index) row.setAttribute('aria-current','step'); else row.removeAttribute('aria-current');
    });
  }
  job.signal.addEventListener('abort', () => {
    button.remove();
    update(started ? '已停止，场景已复位' : '计划已取消');
    archive();
    report(id,'stopped');
  }, {once:true});
  async function start() {
    if (job !== current || started) return;
    started = true;
    button.textContent = '停止执行';
    button.onclick = stopDeskTask;
    report(id,'running');
    update('准备执行',0);
    try {
      const result = await world.playPickup(item,job.signal,index => {
        const label = `${index+1}/${steps.length} · ${steps[index].label}`;
        setMotion('pickup',label);
        update('仿真执行中',index);
      },destination);
      if (job !== current) return;
      if (result === 'stopped') return stopDeskTask();
      update(result === 'already' ? '物品已经在目标位置，无需重复执行' : '仿真执行完成',steps.length);
      report(id,'completed');
    } catch (error) {
      if (job !== current) return;
      update(`未执行 · ${error.message}`);
      report(id,'failed');
    } finally {
      if (current === job) { current = null; archive(); }
    }
  }
  if (plan.preview) {
    button.textContent = '执行计划';
    button.onclick = start;
    update('等待执行');
  } else start();
}
