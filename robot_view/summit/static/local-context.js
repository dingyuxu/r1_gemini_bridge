import { $ } from './common.js';

// Page-local only. Do not send the device's precise coordinates, even to the bridge.
export function setupLocation(changed) {
  const dialog = $('#locationDialog'), button = $('#locationButton'), city = $('#city');
  const device = $('#useDevice'), status = $('#locationStatus');
  let place = {mode:'booth'}, request = 0;
  function select(next) {
    const clearPrevious = next.mode === 'off' || place.mode === 'device';
    place = next;
    const label = next.city || ({booth:'北京 · 展台', device:'设备附近', off:'位置已关'})[next.mode];
    button.querySelector('span').textContent = label;
    button.title = `天气与附近搜索：${label}`;
    dialog.close();
    changed(clearPrevious);
  }
  button.onclick = () => {
    request++;
    city.value = place.city || '';
    status.textContent = '';
    device.disabled = false;
    dialog.showModal();
  };
  $('#closeLocation').onclick = () => dialog.close();
  $('#useBooth').onclick = () => select({mode:'booth'});
  $('#useNone').onclick = () => select({mode:'off'});
  $('#cityForm').onsubmit = event => {
    event.preventDefault();
    const name = city.value.trim();
    if (!/^\p{L}[\p{L}\p{N} .·'’-]{0,39}$/u.test(name)) {
      status.textContent = '请输入城市名，例如北京、上海或 San Francisco。';
      return;
    }
    select({mode:'city', city:name});
  };
  device.onclick = () => {
    const token = ++request;
    const current = () => dialog.open && token === request;
    const failed = () => {
      if (!current()) return;
      status.textContent = '未获取到定位，仍使用原设置。可以手动输入城市。';
      device.disabled = false;
    };
    device.disabled = true;
    status.textContent = '正在请求浏览器定位…';
    try {
      if (!navigator.geolocation) return failed();
      navigator.geolocation.getCurrentPosition(({coords}) => {
        if (!current()) return;
        const {latitude, longitude} = coords;
        if (!Number.isFinite(latitude) || !Number.isFinite(longitude) || Math.abs(latitude) > 90 || Math.abs(longitude) > 180) return failed();
        select({mode:'device', lat10:Math.round(latitude * 10), lon10:Math.round(longitude * 10)});
      }, failed, {enableHighAccuracy:false, timeout:10000, maximumAge:60000});
    } catch { failed(); }
  };
  return () => ({...place, offset:place.mode === 'booth' ? 480 : -new Date().getTimezoneOffset()});
}

function link(title, uri) {
  const a = document.createElement('a');
  a.href = uri;
  a.textContent = title;
  a.target = '_blank';
  a.rel = 'noopener noreferrer';
  return a;
}

// Only provider grounding metadata reaches this path. Never render model text as HTML.
export function showSources(bubble, {sources, suggestions, queries}) {
  bubble.classList.add('grounded');
  const row = document.createElement('span');
  row.className = 'search-sources';
  if (suggestions) {
    // Keep the returned Google search entry point intact, outside the app's origin.
    const frame = document.createElement('iframe');
    frame.title = 'Google 搜索建议';
    frame.sandbox = 'allow-popups allow-popups-to-escape-sandbox';
    frame.referrerPolicy = 'no-referrer';
    frame.srcdoc = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data: https://www.gstatic.com; base-uri 'none'; form-action 'none'"><meta name="referrer" content="no-referrer"><base target="_blank">` + suggestions;
    row.append(frame);
  } else {
    row.append('Google 搜索');
    for (const query of queries) row.append(link(query, `https://www.google.com/search?q=${encodeURIComponent(query)}`));
  }
  for (const {title, uri} of sources) {
    if (uri.startsWith('https://')) row.append(link(title, uri));
  }
  bubble.append(row);
}
