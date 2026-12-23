import { $, icon, sound, toast } from './common.js';
import * as game from './game.js';
import * as sim from './simulation.js';

const demos = {game, sim};
function navigate() {
  if (location.hash === '#plan') history.replaceState(null, '', '#sim/plan');
  const current = ['#sim/plan', '#sim'].includes(location.hash) ? '#sim' : '#game';
  for (const [id, demo] of Object.entries(demos)) {
    const page = $(`#${id}`);
    if (!page.hidden && page.id !== current.slice(1)) demo.leave();
    page.hidden = `#${id}` !== current;
  }
  document.querySelectorAll('nav a').forEach(a => {
    if (a.hash === (a.closest('.panel-switch') ? location.hash : current)) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  $('#toast').hidden = true;
  if (current === '#sim') sim.enter();
  window.scrollTo(0, 0);
}
function leave() {
  for (const [id, demo] of Object.entries(demos)) if (!$(`#${id}`).hidden) demo.leave();
}
window.addEventListener('hashchange', navigate);
window.addEventListener('pagehide', leave);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) leave();
  else if (!$('#sim').hidden) sim.enter();
});
window.addEventListener('keydown', e => {
  if ($('#sourceDialog').open || e.repeat || e.isComposing || e.metaKey || e.ctrlKey || e.altKey || e.target.matches('input, select')) return;
  if (e.code === 'Space' && e.target.matches('button:focus-visible')) return;
  if (!$('#sim').hidden) sim.shortcut(e);
  else game.shortcut(e);
});
$('#sound').onclick = e => {
  const button = e.currentTarget;
  const on = button.ariaPressed !== 'true';
  button.ariaPressed = String(on);
  button.title = on ? '关闭音效' : '开启音效';
  icon(button, on ? 'speaker' : 'mute');
  if (!on) sim.mute();
  sound([523, 784]);
};
$('#fullscreen').onclick = async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch { toast('请在浏览器中按 Control + ⌘ + F 切换全屏'); }
};
document.addEventListener('fullscreenchange', () => {
  const button = $('#fullscreen');
  button.title = button.ariaLabel = document.fullscreenElement ? '退出全屏' : '进入全屏';
  icon(button, document.fullscreenElement ? 'shrink' : 'fullscreen');
});
navigate();
