// One allowlisted selection for Live chat, photo planning and camera scans.
const selector = document.querySelector('#talkModel');
const choices = new Map([['live1','Live 1'], ['live38','3.8 Live'], ['er2','ER Streaming']]);
const catalog = new Map();
const storageKey = 'summit:stream';

// This is a presentation preference, not a user-supplied endpoint or model ID.
const live1Demo = new URLSearchParams(globalThis.location?.search).get('model') === 'live1';
export function selectedModel() { return catalog.get(live1Demo ? 'live1' : selector.value); }

export function fillModels(status) {
  selector.replaceChildren();
  catalog.clear();
  for (const [key, label] of choices) {
    const stream = status.streams.find(entry => entry.key === key);
    if (!stream) throw new Error(`缺少 ${label} 配置`);
    catalog.set(key, live1Demo ? {...stream, demoOnly:true} : stream);
    const option = new Option(key === 'live1' && !stream.enabled ? `${label}（未配置）` : label, key);
    option.disabled = !stream.enabled;
    option.title = stream.reason || [stream.model, stream.location].filter(Boolean).join(' · ');
    selector.append(option);
  }
  // A Live 1 demo must not restore a different model from a previous session.
  // Keep the normal selector and its saved preference untouched on other URLs.
  if (live1Demo) {
    selector.value = 'live1';
    selector.disabled = true;
    selector.title = selectedModel().reason || '本次演示仅使用 gemini-live-1';
    return;
  }
  const enabled = [...catalog.values()].filter(entry => entry.enabled);
  let last;
  try { last = sessionStorage.getItem(storageKey); } catch { /* optional */ }
  // Never restore a stale Live 1 choice if the deployment no longer offers it.
  const preferred = status.provider === 'vertex' ? 'live38' : 'live1';
  selector.value = enabled.find(entry => entry.key === last)?.key ??
    enabled.find(entry => entry.key === preferred)?.key ?? enabled[0]?.key ?? preferred;
  selector.disabled = !enabled.length;
  if (last && last !== selector.value) {
    try { sessionStorage.removeItem(storageKey); } catch { /* optional */ }
  }
  selector.addEventListener('change', () => {
    try { sessionStorage.setItem(storageKey, selector.value); } catch { /* optional */ }
  });
}
