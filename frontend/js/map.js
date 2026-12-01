// Same-origin when served by Flask (port 5000); otherwise talk to the local Flask server.
const API = location.port === '5000' ? '/api' : 'http://localhost:5000/api';

const ZOMBA = [-15.3833, 35.3333];
const map = L.map('map', { zoomControl: false }).setView(ZOMBA, 13);

L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
  attribution: '&copy; OpenStreetMap contributors',
  maxZoom: 19
}).addTo(map);

L.control.zoom({ position: 'bottomright' }).addTo(map);

const $ = (id) => document.getElementById(id);

const TYPE_META = {
  hospital: { label: 'HOSPITAL / ER',  color: 'red',  symbol: '+', css: 'var(--red)' },
  police:   { label: 'POLICE STATION', color: 'blue', symbol: 'P', css: 'var(--blue)' },
  fire:     { label: 'FIRE STATION',   color: 'red',  symbol: 'F', css: 'var(--red)' }
};
const PILL_TYPES = { 'All Units': 'all', 'Hospitals (ER)': 'hospital', 'Police': 'police' };
const RATING = {
  good:    { color: '#2563eb', text: 'Good' },
  fair:    { color: '#f59e0b', text: 'Fair' },
  poor:    { color: '#dc2626', text: 'Poor' },
  unknown: { color: '#2563eb', text: 'Unknown' }
};
const ISSUE_TYPES = ['Pothole', 'Damaged road', 'Flooded road', 'Washed out', 'Under repair'];
const SEVERITIES = ['Low', 'Medium', 'High'];

function pinIcon(color, symbol) {
  return L.divIcon({
    className: '',
    iconSize: [30, 30],
    iconAnchor: [15, 30],
    html: `<div class="pin ${color}"><span>${symbol}</span></div>`
  });
}

async function getJSON(url) {
  const res = await fetch(url);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

let extraCards = [];
function clearExtraCards() {
  extraCards.forEach((c) => c.remove());
  extraCards = [];
  document.querySelector('.panel').classList.remove('multi');
}

function setState(state) {
  if (state !== 'result') clearExtraCards();
  $('idle').classList.toggle('hidden', state !== 'idle');
  $('loading').classList.toggle('hidden', state !== 'loading');
  $('result').classList.toggle('hidden', state !== 'result');
}

const fmtTime = (m) => (m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')} min`);

// ---------- facilities from the database ----------
const facilityLayer = L.layerGroup().addTo(map);
const reportLayer = L.layerGroup().addTo(map); // invisible hover targets, one per reported spot

const warnStyle = document.createElement('style');
warnStyle.textContent = '.leaflet-tooltip.road-warning{background:#fef3c7;color:#92400e;'
  + 'border:1px solid #f59e0b;font-weight:600;font-size:13px}'
  + '.leaflet-tooltip.road-warning::before{display:none}';
document.head.appendChild(warnStyle);

// Layout: panel never runs off-screen; compact cards when two results are shown
const layoutStyle = document.createElement('style');
layoutStyle.textContent = `
.panel { max-height: calc(100vh - 32px); overflow-y: auto; }
@media (max-width: 700px) { .panel { max-height: 65vh; } }
.stat strong { white-space: nowrap; }
.road-line { margin-top: 10px; }
.result + .result { margin-top: 8px; }
.panel.multi .panel-header { margin-bottom: 8px; }
.panel.multi .pills { margin-bottom: 8px; gap: 6px; }
.panel.multi .result { padding: 10px 12px; }
.panel.multi .facility { font-size: 16px; margin: 6px 0 8px; }
.panel.multi .stats { gap: 8px; }
.panel.multi .stat { padding: 8px 10px; }
.panel.multi .stat .label { font-size: 11px; margin-bottom: 2px; }
.panel.multi .stat strong { font-size: 22px; }
.panel.multi .tech { display: none; }
.panel.multi .road-line { margin-top: 6px; }
.alt { margin-top: 8px; font-size: 12px; line-height: 1.4; color: #166534; }
.alt .pill { margin-top: 6px; }
`;
document.head.appendChild(layoutStyle);

async function loadReports() {
  const haz = await getJSON(`${API}/hazards`);
  reportLayer.clearLayers();
  haz.features.forEach((f) => {
    const centre = L.geoJSON(f).getBounds().getCenter();
    L.circleMarker(centre, { radius: 16, stroke: false, fill: true, fillOpacity: 0 })
      .bindTooltip(`\u26A0\uFE0F ${f.properties.hazard_type} (${f.properties.severity})`,
                   { sticky: true, className: 'road-warning' })
      .addTo(reportLayer);
  });
}

async function loadLayers() {
  const fac = await getJSON(`${API}/facilities`);
  facilityLayer.clearLayers();
  L.geoJSON(fac, {
    pointToLayer: (f, latlng) => {
      const m = TYPE_META[f.properties.type] || TYPE_META.hospital;
      return L.marker(latlng, { icon: pinIcon(m.color, m.symbol) });
    },
    onEachFeature: (f, layer) => layer.bindTooltip(f.properties.name)
  }).addTo(facilityLayer);
}

// ---------- Zomba district: outline, dimmed surroundings, limited panning ----------
let districtBounds = null;

function outerRings(geom) {  // outer ring of each polygon, as [lat, lng]
  const polys = geom.type === 'Polygon' ? [geom.coordinates] : geom.coordinates;
  return polys.map((poly) => poly[0].map(([lng, lat]) => [lat, lng]));
}

async function loadBoundary() {
  const data = await getJSON(`${API}/boundary`);
  const f = data.features[0];
  if (!f) return;
  const outline = L.geoJSON(f, { style: { color: '#0f172a', weight: 2, fill: false, interactive: false } }).addTo(map);
  const world = [[-85, -180], [-85, 180], [85, 180], [85, -180]];
  L.polygon([world, ...outerRings(f.geometry)], {
    stroke: false, fillColor: '#0f172a', fillOpacity: 0.35, interactive: false
  }).addTo(map);
  districtBounds = outline.getBounds();
  const limit = districtBounds.pad(0.15);
  map.setMaxBounds(limit);
  map.setMinZoom(map.getBoundsZoom(limit));
  if (!startPoint) map.fitBounds(districtBounds);
}

// ---------- routing ----------
let selectedType = 'all';
let travelMode = 'car';
let startPoint = null;
let startMarker = null;
let routeLines = [];
let altLines = [];

function clearLines() {
  routeLines.forEach((l) => l.remove());
  altLines.forEach((l) => l.remove());
  routeLines = [];
  altLines = [];
}

function fitOpts() {
  const onDesktop = window.innerWidth > 700;
  return {
    paddingTopLeft: onDesktop ? [430, 60] : [30, 60],
    paddingBottomRight: [40, onDesktop ? 40 : 300]
  };
}

// "Safer route" suggestion inside a result card (only when the backend found a real detour)
function buildAlt(card, data) {
  let box = card.querySelector('.alt');
  if (!box) {
    box = document.createElement('div');
    box.className = 'alt';
    card.appendChild(box);
  }
  box.textContent = '';
  const a = data.alternative;
  if (!a) return;

  const info = document.createElement('div');
  const extra = a.extra_min === 0 ? 'same time' : `${a.extra_min > 0 ? '+' : '\u2212'}${Math.abs(a.extra_min)} min`;
  info.textContent = `Safer route: ${fmtTime(a.eta_min)} \u00B7 ${a.distance_km.toFixed(1)} km (${extra}). ${a.summary}`;
  const btn = makePill('Show safer route');
  let line = null;
  btn.addEventListener('click', () => {
    if (line) {
      line.remove();
      altLines = altLines.filter((l) => l !== line);
      line = null;
      btn.textContent = 'Show safer route';
      btn.classList.remove('active');
      return;
    }
    line = L.polyline(a.path, { color: '#16a34a', weight: 6, opacity: 0.95 }).addTo(map);
    altLines.push(line);
    btn.textContent = 'Hide safer route';
    btn.classList.add('active');
    map.fitBounds(L.featureGroup([...routeLines, line]).getBounds(), fitOpts());
  });
  box.append(info, btn);
}
let requestId = 0;

function fillCard(card, data, mode) {
  const c = data.condition;
  const meta = TYPE_META[data.facility.type] || TYPE_META.hospital;
  card.querySelector('.facility').textContent = data.facility.name;
  const badge = card.querySelector('.badge');
  badge.textContent = meta.label;
  badge.style.backgroundColor = meta.css;
  card.querySelector('#eta').textContent = fmtTime(data.eta_min);
  card.querySelector('#dist').textContent = `${data.distance_km.toFixed(1)} km`;

  let line = card.querySelector('.road-line');
  if (!line) {
    line = document.createElement('div');
    line.className = 'road-line';
    line.style.cssText = 'font-size:13px;color:#475569';
    card.appendChild(line);
  }
  line.textContent = `${mode === 'walk' ? 'Walking' : 'Driving'} · road condition: ${RATING[c.rating].text}`
    + (c.rating === 'unknown' ? ' (limited data)' : '');

  const warning = card.querySelector('#hazard-warning');
  const bad = c.rating === 'poor' || c.rating === 'fair';
  warning.classList.toggle('hidden', !bad);
  if (bad) warning.querySelector('span').textContent = `Road condition: ${RATING[c.rating].text}. ${c.message}`;
  buildAlt(card, data);
}

function showRoutes(data) {
  clearExtraCards();
  clearLines();
  // first route solid, second dashed so both stay visible where they share roads
  routeLines = data.routes.map((r, i) => L.polyline(r.path, {
    color: RATING[r.condition.rating].color,
    weight: i === 0 ? 7 : 5,
    opacity: 0.95,
    dashArray: i === 0 ? null : '10 10'
  }).addTo(map));

  const main = $('result');
  fillCard(main, data.routes[0], data.mode);
  setState('result');

  let anchor = main;
  data.routes.slice(1).forEach((r) => {
    const clone = main.cloneNode(true);
    fillCard(clone, r, data.mode);
    clone.querySelectorAll('[id]').forEach((el) => el.removeAttribute('id'));
    clone.removeAttribute('id');
    clone.classList.remove('hidden');
    anchor.insertAdjacentElement('afterend', clone);
    extraCards.push(clone);
    anchor = clone;
  });

  document.querySelector('.panel').classList.toggle('multi', data.routes.length > 1);
  map.fitBounds(L.featureGroup(routeLines).getBounds(), fitOpts());
}

async function requestRoute() {
  if (!startPoint) return;
  const thisRequest = ++requestId;
  clearLines();
  setState('loading');
  try {
    const q = new URLSearchParams({ lat: startPoint[0], lng: startPoint[1], type: selectedType, mode: travelMode });
    const data = await getJSON(`${API}/route?${q}`);
    if (thisRequest !== requestId) return;
    showRoutes(data);
  } catch (err) {
    if (thisRequest !== requestId) return;
    $('idle').textContent = err.message;
    setState('idle');
  }
}

function setStart(latlng) {
  startPoint = latlng;
  if (startMarker) startMarker.remove();
  startMarker = L.marker(latlng, { icon: pinIcon('blue', '●') }).addTo(map);
  requestRoute();
}

// ---------- controls ----------
const facilityPills = document.querySelectorAll('.pill');
facilityPills.forEach((pill) => {
  pill.addEventListener('click', () => {
    facilityPills.forEach((p) => p.classList.remove('active'));
    pill.classList.add('active');
    selectedType = PILL_TYPES[pill.textContent.trim()] || 'all';
    requestRoute();
  });
});

// Second row: Car / Walking toggle + "Report road issue"
const makePill = (text) => {
  const b = facilityPills[0].cloneNode(false);
  b.classList.remove('active');
  b.textContent = text;
  return b;
};
const carPill = makePill('Car');
const walkPill = makePill('Walking');
const reportPill = makePill('Report road issue');
carPill.classList.add('active');
const row = document.createElement('div');
row.className = facilityPills[0].parentElement.className;
row.style.marginTop = '8px';
row.append(carPill, walkPill, reportPill);
facilityPills[0].parentElement.insertAdjacentElement('afterend', row);

[[carPill, 'car'], [walkPill, 'walk']].forEach(([pill, mode]) => {
  pill.addEventListener('click', () => {
    travelMode = mode;
    carPill.classList.toggle('active', mode === 'car');
    walkPill.classList.toggle('active', mode === 'walk');
    requestRoute();
  });
});

// ---------- map click = choose the start point ----------
map.on('click', (e) => setStart([e.latlng.lat, e.latlng.lng]));

// ---------- report a problem on the road you are on (GPS, reviewed by our team) ----------
const formStyle = document.createElement('style');
formStyle.textContent = `
.report-box { margin-top: 8px; padding: 12px; border: 1px solid #e2e8f0; border-radius: 12px; background: #fff; font-size: 13px; color: #334155; }
.report-box p { margin: 4px 0 8px; line-height: 1.4; color: #64748b; font-size: 12px; }
.report-box label { display: block; margin-top: 6px; font-weight: 600; }
.report-box select, .report-box textarea { display: block; width: 100%; box-sizing: border-box; margin-top: 3px; padding: 6px 8px; border: 1px solid #cbd5e1; border-radius: 8px; font: inherit; font-weight: 400; }
.rp-actions { display: flex; gap: 8px; margin-top: 10px; }
.rp-msg { margin-top: 8px; font-size: 12px; min-height: 16px; }
.rp-msg.ok { color: #166534; } .rp-msg.err { color: #b91c1c; }
.legend { background: rgba(255,255,255,.96); padding: 10px 12px; border-radius: 12px; box-shadow: 0 2px 10px rgba(0,0,0,.18); font-size: 12px; color: #334155; line-height: 1.45; max-width: 250px; }
.legend h4 { margin: 0 0 6px; font-size: 12px; cursor: pointer; display: flex; justify-content: space-between; gap: 12px; }
.legend .row { display: flex; align-items: center; gap: 8px; margin: 4px 0; }
.legend .swatch { width: 28px; flex: none; border-top: 5px solid; border-radius: 3px; }
.legend .swatch.dashed { border-top-style: dashed; }
.legend.collapsed .body { display: none; }
`;
document.head.appendChild(formStyle);

const reportBox = document.createElement('div');
reportBox.className = 'report-box hidden';
reportBox.innerHTML = `
  <strong>Report a road problem</strong>
  <p>We use your current location to find the road you are on. Our team reviews every report before it is shown to others.</p>
  <label>Problem<select id="rp-type"></select></label>
  <label>Severity<select id="rp-sev"></select></label>
  <label>Note (optional)<textarea id="rp-note" maxlength="200" rows="2" placeholder="e.g. deep potholes near the junction"></textarea></label>
  <div class="rp-actions"></div>
  <div class="rp-msg" role="status"></div>`;
row.insertAdjacentElement('afterend', reportBox);

const rpType = reportBox.querySelector('#rp-type');
const rpSev = reportBox.querySelector('#rp-sev');
const rpNote = reportBox.querySelector('#rp-note');
const rpMsg = reportBox.querySelector('.rp-msg');
let demoReports = false;  // set on the server for PC testing: reports use the start pin instead of GPS
getJSON(`${API}/config`).then((cfg) => {
  demoReports = !!cfg.demo_reports;
  if (demoReports) reportBox.querySelector('p').textContent =
    'Demo mode: the report is placed at your blue start pin (tap the map to move it). Our team reviews every report.';
}).catch(() => {});
ISSUE_TYPES.forEach((t) => rpType.add(new Option(t, t)));
SEVERITIES.forEach((v) => rpSev.add(new Option(v, v, false, v === 'Medium')));
const sendBtn = makePill('Send report');
sendBtn.classList.add('active');
const cancelBtn = makePill('Cancel');
reportBox.querySelector('.rp-actions').append(sendBtn, cancelBtn);

function showReportMsg(text, ok) {
  rpMsg.textContent = text;
  rpMsg.className = 'rp-msg ' + (ok ? 'ok' : 'err');
}
function toggleReport(open) {
  reportBox.classList.toggle('hidden', !open);
  reportPill.classList.toggle('active', open);
  if (open) showReportMsg('', true);
}
reportPill.addEventListener('click', () => toggleReport(reportBox.classList.contains('hidden')));
cancelBtn.addEventListener('click', () => toggleReport(false));

// ---------- GPS: find where the user is ----------
const gpsStyle = document.createElement('style');
gpsStyle.textContent = `
.gps-toast { position: fixed; left: 50%; bottom: 28px; transform: translateX(-50%); z-index: 1000; max-width: 90%;
  background: #0f172a; color: #fff; padding: 10px 16px; border-radius: 10px; font-size: 13px; box-shadow: 0 4px 14px rgba(0,0,0,.3); }
.gps-toast.hidden { display: none; }
.locate-ctl a { display: block; width: 34px; height: 34px; line-height: 34px; text-align: center; font-size: 20px; cursor: pointer; text-decoration: none; color: #1d4ed8; background: #fff; }
.locate-ctl a.busy { opacity: .45; }
`;
document.head.appendChild(gpsStyle);

const toast = document.createElement('div');
toast.className = 'gps-toast hidden';
document.body.appendChild(toast);
let toastTimer = null;
function showToast(text, ms = 6000) {
  toast.textContent = text;
  toast.classList.remove('hidden');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.add('hidden'), ms);
}

// Watch the GPS for a few seconds and keep the most accurate reading
function getBestFix(timeoutMs = 12000, goodEnoughM = 30) {
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) return reject(new Error('Your browser does not support location.'));
    let best = null;
    let done = false;
    let watchId = null;
    let timer = null;
    const finish = (err) => {
      if (done) return;
      done = true;
      navigator.geolocation.clearWatch(watchId);
      clearTimeout(timer);
      if (err) reject(err);
      else if (best) resolve(best);
      else reject(new Error('Could not get your location. Try again in an open area.'));
    };
    watchId = navigator.geolocation.watchPosition(
      (pos) => {
        const c = pos.coords;
        if (!best || c.accuracy < best.accuracy) best = { latitude: c.latitude, longitude: c.longitude, accuracy: c.accuracy };
        if (c.accuracy <= goodEnoughM) finish();
      },
      (err) => {
        if (err.code === 1) finish(new Error('Location permission was denied. Allow location access, or tap the map to set your position.'));
      },
      { enableHighAccuracy: true, timeout: timeoutMs, maximumAge: 0 }
    );
    timer = setTimeout(() => finish(), timeoutMs);
  });
}

let accuracyCircle = null;
let locating = false;
async function locateMe() {
  if (locating) return;
  locating = true;
  locateLink.classList.add('busy');
  showToast('Finding your location\u2026', 15000);
  try {
    const c = await getBestFix();
    const p = [c.latitude, c.longitude];
    if (accuracyCircle) accuracyCircle.remove();
    accuracyCircle = L.circle(p, { radius: c.accuracy, weight: 1, color: '#2563eb', fillOpacity: 0.1, interactive: false }).addTo(map);
    map.setView(p, c.accuracy > 200 ? 15 : 16);
    setStart(p);
    showToast(c.accuracy <= 100
      ? `Location found (accurate to about ${Math.round(c.accuracy)} m).`
      : `Your location is approximate (about ${Math.round(c.accuracy)} m). Tap the map to set your exact position.`, 8000);
  } catch (err) {
    showToast(err.message, 8000);
  } finally {
    locating = false;
    locateLink.classList.remove('busy');
  }
}

const locateCtl = L.control({ position: 'bottomright' });
let locateLink = null;
locateCtl.onAdd = () => {
  const div = L.DomUtil.create('div', 'leaflet-bar locate-ctl');
  locateLink = L.DomUtil.create('a', '', div);
  locateLink.href = '#';
  locateLink.title = 'Use my location';
  locateLink.setAttribute('role', 'button');
  locateLink.textContent = '\u25CE';
  L.DomEvent.disableClickPropagation(div);
  L.DomEvent.on(locateLink, 'click', (e) => { L.DomEvent.preventDefault(e); locateMe(); });
  return div;
};
locateCtl.addTo(map);

sendBtn.addEventListener('click', async () => {
  sendBtn.disabled = true;
  showReportMsg('Getting your location\u2026', true);
  try {
    let c;
    if (demoReports) {
      if (!startPoint) throw new Error('Demo mode: tap the map to set your position first.');
      c = { latitude: startPoint[0], longitude: startPoint[1], accuracy: 0 };
    } else {
      c = await getBestFix();
    }
    const res = await fetch(`${API}/reports`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ lat: c.latitude, lng: c.longitude, accuracy_m: c.accuracy,
                             hazard_type: rpType.value, severity: rpSev.value, description: rpNote.value.trim() })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Could not send your report.');
    rpNote.value = '';
    showReportMsg(`Thank you! Reported on ${data.road}. Our team will review it.`, true);
  } catch (err) {
    showReportMsg(err.message, false);
  } finally {
    sendBtn.disabled = false;
  }
});

// ---------- legend: what the route colours mean ----------
const legend = L.control({ position: 'topright' });
legend.onAdd = () => {
  const div = L.DomUtil.create('div', 'legend');
  div.innerHTML = `<h4>Map legend <span>\u25BE</span></h4><div class="body">
    <div class="row"><span class="swatch" style="border-color:#2563eb"></span>Good road, or no problems recorded</div>
    <div class="row"><span class="swatch" style="border-color:#f59e0b"></span>Fair: gravel or uneven surface</div>
    <div class="row"><span class="swatch" style="border-color:#dc2626"></span>Poor: rough road or a confirmed problem</div>
    <div class="row"><span class="swatch" style="border-color:#16a34a"></span>Safer alternative route</div>
    <div class="row"><span class="swatch dashed" style="border-color:#475569"></span>Second unit (dashed line)</div>
    <div class="row"><span style="color:#dc2626;font-weight:700">+</span> Hospital &nbsp;<span style="color:#2563eb;font-weight:700">P</span> Police</div>
    <div class="row">Hover a spot on the map to see a confirmed road problem</div></div>`;
  L.DomEvent.disableClickPropagation(div);
  div.querySelector('h4').addEventListener('click', () => div.classList.toggle('collapsed'));
  if (window.innerWidth <= 700) div.classList.add('collapsed');
  return div;
};
legend.addTo(map);

// Address search: geocode with Nominatim and use the result as the start point
$('custom-search').addEventListener('keypress', async function (e) {
  if (e.key !== 'Enter' || !this.value) return;
  try {
    const vb = districtBounds
      ? `&viewbox=${districtBounds.getWest()},${districtBounds.getNorth()},${districtBounds.getEast()},${districtBounds.getSouth()}&bounded=1`
      : '';
    const url = `https://nominatim.openstreetmap.org/search?format=json&limit=1&countrycodes=mw${vb}&q=${encodeURIComponent(this.value)}`;
    const data = await getJSON(url);
    if (!data.length) { alert('Location not found. Please try another search.'); return; }
    setStart([parseFloat(data[0].lat), parseFloat(data[0].lon)]);
  } catch (err) {
    console.error('Geocoding error:', err);
  }
});

// ---------- startup ----------
loadLayers().catch((err) => console.error('Could not load map layers:', err));
loadReports().catch((err) => console.error('Could not load road reports:', err));
loadBoundary().catch((err) => console.error('Could not load district boundary:', err));
getJSON(`${API}/health`).catch(() => {
  const status = document.querySelector('.status');
  status.lastChild.textContent = 'DB Offline';
  status.querySelector('.dot').style.background = '#dc2626';
});

// Open the app on a ready-made start point: http://localhost:5000/#-15.39,35.31
function startFromHash() {
  const m = location.hash.match(/^#(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)$/);
  if (!m) return;
  const p = [parseFloat(m[1]), parseFloat(m[2])];
  map.setView(p, 15);
  setStart(p);
}
window.addEventListener('hashchange', startFromHash);
startFromHash();

// Start from the user's GPS position (unless a #lat,lng demo link was opened)
if (!/^#-?\d/.test(location.hash)) locateMe();
