import { $, toast } from './common.js';

// Anonymous booth participants, not biometric identities or login accounts.
const key = 'summit:rps:player';
export function roundId() {
  // randomUUID needs a secure context; retain button play on HTTP LAN demos.
  if (crypto.randomUUID) return crypto.randomUUID();
  const data = crypto.getRandomValues(new Uint8Array(16));
  data[6] = (data[6] & 15) | 64;
  data[8] = (data[8] & 63) | 128;
  return Array.from(data,b => b.toString(16).padStart(2,'0')).join('');
}
function playerId(fresh = false) {
  const id = roundId();
  try {
    const saved = sessionStorage.getItem(key);
    if (!fresh && saved && /^[0-9a-f]{32}$/i.test(saved.replaceAll('-',''))) return saved;
    sessionStorage.setItem(key,id);
  } catch { /* The in-memory ID still works in private windows. */ }
  return id;
}
let player = playerId(), pending = Promise.resolve(), changed = 0;
export const currentPlayer = () => player;
export function newPlayer() { player = playerId(true); }

export function outcome(move, robot) {
  if (move === robot) return 'draws';
  return ({rock:'scissors',scissors:'paper',paper:'rock'})[move] === robot ? 'wins' : 'losses';
}
function paint(data) {
  for (const field of ['players','rounds','wins','losses','draws']) {
    $('#stat'+field[0].toUpperCase()+field.slice(1)).textContent = data[field];
  }
  $('#statsTotal').textContent = `${data.players} 人 · ${data.rounds} 局`;
  $('#statsRecord').textContent = `${data.wins} 胜 ${data.losses} 负 ${data.draws} 平`;
  $('#statsDay').textContent = `${data.day} · 北京时间 · 玩家视角`;
  $('#statsNote').textContent = data.scope === 'shared' ? '所有展台共享 · 每天零点更新' : '当前服务实例的所有玩家 · 未接共享存储，实例重启后重置';
}
async function request(entry) {
  const init = {cache:'no-store', signal:AbortSignal.timeout(12000)};
  if (entry) Object.assign(init,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(entry)});
  const res = await fetch(entry ? '/api/rps/round' : '/api/rps/today',init);
  if (!res.ok) throw new Error('统计暂不可用');
  return res.json();
}
export async function refresh() {
  const version = changed;
  try {
    const data = await request();
    if (version === changed) paint(data);
  } catch { if (version === changed) $('#statsNote').textContent = '统计暂时无法同步，请稍后再试。'; }
}
export function saveRound(entry) {
  const snapshot = {...entry};
  pending = pending.then(async () => {
    try {
      let data;
      try { data = await request(snapshot); } catch { data = await request(snapshot); }
      changed++;
      paint(data);
    } catch { toast('战绩同步失败，本局只显示在本机。'); }
  });
  return pending;
}
export function setupScores() {
  const open = () => { $('#statsDialog').showModal(); refresh(); };
  $('#statsButton').onclick = open;
  $('#openLog').onclick = open;
  $('#closeStats').onclick = () => $('#statsDialog').close();
  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 30000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
}
