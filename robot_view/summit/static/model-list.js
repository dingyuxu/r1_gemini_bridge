// 显示名来自服务端配置的模型 ID；真正的请求只传服务端允许的短名称。
const names = {helium:'Helium', flash:'Flash', pro:'Pro', er2:'ER2'};
export const shortName = key => names[key] || key;
export const scanModel = key => key === 'live' ? 'flash' : key;

export function fillModels(select, status, {live = false, er2 = false, local = false, initial}) {
  select.replaceChildren();
  function group(label, entries, enabled) {
    const section = document.createElement('optgroup');
    section.label = label;
    for (const [key, id] of entries) {
      const option = new Option(id === 'gemini-helium' ? 'Gemini Helium' : id, key);
      option.title = id;
      option.disabled = !enabled;
      section.append(option);
    }
    select.append(section);
  }
  if (live) group('连续语音对话', [['live', status.live]], status.google);
  const via = status.provider === 'vertex' ? 'Vertex AI' : 'Gemini API';
  group(`${live ? '单轮语音与图文' : '多模态识别'} · ${via}`, Object.entries(status.models), status.google);
  if (er2) group('机器人视觉', [['er2', 'Gemini Robotics-ER 2']], status.configured);
  if (local) group('离线', [['local', '本地示例']], true);
  const enabled = [...select.options].filter(o => !o.disabled);
  const storageKey = `summit:${select.id}`;
  let last;
  try { last = sessionStorage.getItem(storageKey); } catch { /* 禁用存储也能选模型 */ }
  select.value = enabled.find(o => o.value === last)?.value ?? enabled.find(o => o.value === initial)?.value
    ?? enabled[0]?.value ?? initial;
  select.disabled = !enabled.length;
  select.addEventListener('change', () => {
    try { sessionStorage.setItem(storageKey, select.value); } catch { /* 仅本次有效 */ }
  });
  return enabled.length > 0;
}
