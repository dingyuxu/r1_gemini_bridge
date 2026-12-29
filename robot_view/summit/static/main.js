import { $, icon, sound, toast } from './common.js';
import * as sim from './simulation.js';

// Old booth bookmarks open the same chat, without starting a camera or a second session.
function navigate() {
  const requested = location.hash;
  if (requested !== '#sim') history.replaceState(null, '', '#sim');
  if (!document.hidden) sim.enter(requested);
}
window.addEventListener('hashchange', navigate);
window.addEventListener('pagehide', sim.leave);
window.addEventListener('pageshow', e => { if (e.persisted) navigate(); });
document.addEventListener('visibilitychange', () => {
  if (document.hidden) sim.leave(); else navigate();
});
window.addEventListener('keydown', e => {
  if (document.querySelector('dialog[open]') || document.getElementById('cloudNotice')?.matches(':popover-open') || e.repeat || e.isComposing || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.code !== 'Escape' && (e.target.matches('input, select') || (e.code === 'Space' && e.target.matches('button')))) return;
  sim.shortcut(e);
});
$('#sound').onclick = e => {
  const button = e.currentTarget;
  const on = button.ariaPressed !== 'true';
  button.ariaPressed = String(on);
  button.title = button.ariaLabel = on ? '关闭音效' : '开启音效';
  icon(button, on ? 'speaker' : 'mute');
  if (!on) sim.mute();
  sound([523, 784]);
};
$('#fullscreen').onclick = async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch { toast('请使用浏览器的全屏功能'); }
};
document.addEventListener('fullscreenchange', () => {
  const button = $('#fullscreen');
  button.title = button.ariaLabel = document.fullscreenElement ? '退出全屏' : '进入全屏';
  icon(button, document.fullscreenElement ? 'shrink' : 'fullscreen');
});
navigate();
