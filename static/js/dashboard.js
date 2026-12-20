/* Logged-in user (set by templates/index.html). Officials can change status and verify repairs. */
const IS_OFFICIAL = (window.CURRENT_USER || {}).role === "official";
/* dashboard.js - map, filters, stats, charts, priority list, upload & detection */
"use strict";

/* If the login has expired, any API call answers 401: go back to the login page. */
const _fetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const r = await _fetch(...args);
  if (r.status === 401) location.href = "/login?next=" + encodeURIComponent(location.pathname);
  return r;
};

const SEV_COLOR = { Low: "#0aac23", Medium: "#fbb315", High: "#dc3c3d" };
const REPAIRED_COLOR = "#8c8c8c";
const SERIES = "#257de0";
const state = { meta: null, events: [], markers: {}, sortKey: "last_reported", sortAsc: false, picking: false };

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

/* ---------------- map ---------------- */
const map = L.map("map", { preferCanvas: true }).setView([12.9716, 77.5946], 12);
L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19, attribution: "&copy; OpenStreetMap contributors",
}).addTo(map);
const markerLayer = L.layerGroup().addTo(map);
const heatLayer = L.heatLayer([], { radius: 28, blur: 22, maxZoom: 15, max: 1.0 });
let pickMarker = null;

const legend = L.control({ position: "bottomright" });
legend.onAdd = () => {
  const d = L.DomUtil.create("div", "legend");
  d.innerHTML = "<b>Severity</b>" +
    Object.entries(SEV_COLOR).map(([k, c]) => `<div><span class="dot" style="background:${c}"></span> ${k}</div>`).join("") +
    `<div><span class="dot" style="background:#fff;border:2px dashed #6b3fd4"></span> Live sensor</div>`;
  return d;
};
legend.addTo(map);

function markerStyle(e) {
  const repaired = e.status === "Repaired";
  return {
    radius: e.severity === "High" ? 9 : e.severity === "Medium" ? 7.5 : 6.5,
    fillColor: repaired ? REPAIRED_COLOR : SEV_COLOR[e.severity],
    fillOpacity: repaired ? 0.55 : 0.9,
    color: e.data_source === "live_sensor" ? "#6b3fd4" : "#ffffff",
    weight: e.data_source === "live_sensor" ? 3 : 2,
    dashArray: e.data_source === "live_sensor" ? "3 3" : null,
  };
}

function popupHtml(e) {
  const img = e.image_path
    ? `<a href="/media/${esc(e.annotated_path || e.image_path)}" target="_blank" rel="noopener"><img src="/media/${esc(e.image_path)}" alt="road image"></a>`
    : `<div class="noimg">No image available</div>`;
  const typeOpts = state.meta.damage_types.map((t) => `<option ${t === e.damage_type ? "selected" : ""}>${t}</option>`).join("");
  const statusOpts = state.meta.statuses.filter((s) => s !== "Repaired").map((s) => `<option ${s === e.status ? "selected" : ""}>${s}</option>`).join("");
  return `<div class="popup">${img}
    <table>
      <tr><td>Damage type</td><td><b>${esc(e.damage_type)}</b></td></tr>
      <tr><td>Severity</td><td><span class="sev ${esc(e.severity)}">${esc(e.severity)}</span></td></tr>
      <tr><td>Confidence</td><td>${(e.confidence * 100).toFixed(0)}%</td></tr>
      <tr><td>Last reported</td><td><b>${esc(e.last_reported || e.timestamp)}</b></td></tr>
      ${e.report_count > 1 ? `<tr><td>First reported</td><td>${esc(e.timestamp)}</td></tr>` : ""}
      <tr><td>Area</td><td>${esc(e.area)}</td></tr>
      <tr><td>Coordinates</td><td>${e.latitude.toFixed(5)}, ${e.longitude.toFixed(5)}</td></tr>
      <tr><td>Priority</td><td><b>${e.priority}</b> (${esc(e.priority_level)})</td></tr>
      <tr><td>Reports</td><td>${e.report_count}${e.nearby ? ` &middot; ${e.nearby} hazards within 300 m` : ""}</td></tr>
      <tr><td>Source</td><td>${e.data_source === "live_sensor" ? `<span class="live">LIVE</span> ${esc(e.bus_id || "")}` : esc(e.data_source)}</td></tr>
      <tr><td>Image</td><td>${esc(e.image_name || "-")}</td></tr>
    </table>
    ${IS_OFFICIAL ? `<div class="actions"><select id="ty-${e.id}" title="Correct the damage type if the AI got it wrong">${typeOpts}</select></div>
    <div class="actions"><select id="st-${e.id}">${statusOpts}</select>
      <button class="btn small" style="margin:0" onclick="setStatus(${e.id})">Save</button></div>
    <div class="actions"><button class="btn small primary" style="margin:0;flex:1"
      onclick="verifyRepair(${e.id})">Repaired? Verify with a new photo</button></div>`
    : `<p class="hint" style="margin:8px 0 0">Status: <b>${esc(e.status)}</b>. A municipal official verifies repairs
      (<a href="/admin/login">official login</a>).</p>`}
  </div>`;
}

async function setStatus(id) {
  const status = $(`st-${id}`).value;
  const damage_type = $(`ty-${id}`).value;
  await fetch(`/api/detections/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status, damage_type }) });
  map.closePopup();
  await refresh();
}
window.setStatus = setStatus;

function verifyRepair(id) {
  const e = state.events.find((x) => x.id === id);
  if (!e) return;
  map.closePopup();
  showReport(true, e);
}
window.verifyRepair = verifyRepair;

function drawMap(events) {
  markerLayer.clearLayers();
  state.markers = {};
  events.forEach((e) => {
    const m = L.circleMarker([e.latitude, e.longitude], markerStyle(e))
      .bindPopup(() => popupHtml(e), { maxWidth: 280, autoPanPadding: [30, 30] })
      .bindTooltip(`${e.damage_type} · ${e.severity}`, { direction: "top" });
    m.addTo(markerLayer);
    state.markers[e.id] = m;
  });
  const w = { Low: 0.35, Medium: 0.65, High: 1.0 };
  state.heatPoints = events.filter((e) => e.status !== "Repaired")
    .map((e) => [e.latitude, e.longitude, w[e.severity] * Math.min(1, 0.6 + 0.1 * e.report_count)]);
  // leaflet.heat can only redraw while it is on the map
  if (map.hasLayer(heatLayer)) heatLayer.setLatLngs(state.heatPoints);
}

function focusEvent(id) {
  const m = state.markers[id];
  if (!m) return;
  $("map").scrollIntoView({ behavior: "smooth", block: "center" });
  if (!map.hasLayer(markerLayer)) { $("lyrMarkers").checked = true; markerLayer.addTo(map); }
  if (map.getZoom() === 16 && map.getCenter().distanceTo(m.getLatLng()) < 5) { m.openPopup(); return; }
  map.once("moveend", () => m.openPopup());
  map.flyTo(m.getLatLng(), 16, { duration: 0.6 });
}

/* ---------------- filters ---------------- */
function buildFilters(meta) {
  $("fType").innerHTML = meta.damage_types.map((t) => `<label><input type="checkbox" value="${t}" checked> ${t}</label>`).join("");
  $("fSeverity").innerHTML = meta.severities.map((s) =>
    `<label><input type="checkbox" value="${s}" checked> <span class="dot" style="background:${SEV_COLOR[s]}"></span> ${s}</label>`).join("");
  meta.statuses.filter((s) => s !== "Repaired").forEach((s) => $("fStatus").insertAdjacentHTML("beforeend", `<option>${s}</option>`));
  const srcName = { dataset: "Dataset", upload: "Photo upload", live_sensor: "Live sensor (bus / phone)" };
  meta.data_sources.forEach((s) => $("fSource").insertAdjacentHTML("beforeend", `<option value="${s}">${srcName[s] || s}</option>`));
  meta.areas.forEach((a) => $("fArea").insertAdjacentHTML("beforeend", `<option>${a}</option>`));
  document.querySelectorAll(".filters input, .filters select").forEach((el) => {
    if (["lyrMarkers", "lyrHeat", "autoRefresh"].includes(el.id)) return;
    el.addEventListener(el.type === "search" ? "input" : "change", debounce(refresh, 250));
  });
}

function checkedValues(id) {
  const boxes = [...document.querySelectorAll(`#${id} input`)];
  const on = boxes.filter((b) => b.checked).map((b) => b.value);
  if (on.length === boxes.length) return "";
  return on.length ? on.join(",") : "__none__";
}

function queryString() {
  const p = new URLSearchParams();
  const add = (k, v) => v && p.set(k, v);
  add("type", checkedValues("fType"));
  add("severity", checkedValues("fSeverity"));
  add("status", $("fStatus").value);
  add("source", $("fSource").value);
  add("area", $("fArea").value);
  add("from", $("fFrom").value);
  add("to", $("fTo").value);
  add("q", $("fQ").value.trim());
  return p.toString();
}

/* ---------------- charts ---------------- */
Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
Chart.defaults.color = "#5f6670";
Chart.defaults.plugins.legend.display = false;
const gridOpts = { color: "#eef0f3" };
const barOpts = (horizontal) => ({
  responsive: true, maintainAspectRatio: false, indexAxis: horizontal ? "y" : "x",
  scales: { x: { grid: horizontal ? gridOpts : { display: false }, beginAtZero: true, ticks: { precision: 0 } },
            y: { grid: horizontal ? { display: false } : gridOpts, beginAtZero: true, ticks: { precision: 0 } } },
  plugins: { tooltip: { displayColors: false } },
});
const charts = {};
function upsertChart(id, type, labels, data, colors, options) {
  if (charts[id]) {
    charts[id].data.labels = labels;
    charts[id].data.datasets[0].data = data;
    charts[id].data.datasets[0].backgroundColor = colors;
    charts[id].update();
    return;
  }
  charts[id] = new Chart($(id), {
    type, data: { labels, datasets: [{ data, backgroundColor: colors, borderColor: type === "line" ? SERIES : colors,
      borderRadius: type === "bar" ? 4 : 0, borderWidth: type === "line" ? 2 : 0, maxBarThickness: 34,
      pointRadius: type === "line" ? 4 : 0, pointHoverRadius: 6, tension: 0.25, fill: false }] },
    options,
  });
}

function drawCharts(s) {
  const short = (t) => t.replace(" Crack", " crack").replace("Damaged ", "").replace("Broken ", "");
  upsertChart("cType", "bar", Object.keys(s.by_type).map(short), Object.values(s.by_type), SERIES, barOpts(true));
  upsertChart("cSeverity", "bar", Object.keys(s.by_severity), Object.values(s.by_severity),
    Object.keys(s.by_severity).map((k) => SEV_COLOR[k]), barOpts(false));
  upsertChart("cTrend", "line", s.weekly_trend.labels, s.weekly_trend.counts, SERIES,
    { ...barOpts(false), interaction: { mode: "index", intersect: false } });
  const areas = Object.entries(s.by_area).slice(0, 8);
  upsertChart("cArea", "bar", areas.map((a) => a[0]), areas.map((a) => a[1]), SERIES, barOpts(true));
}

/* ---------------- tiles, priority, table ---------------- */
function drawTiles(s) {
  $("tTotal").textContent = s.total;
  $("tOpen").textContent = s.open;
  $("tHigh").textContent = s.high_open;
  $("tCritical").textContent = s.critical;
  $("tRepaired").textContent = s.repaired;
  $("tWeek").textContent = s.last_7_days;
}

function drawPriority(list) {
  $("priorityList").innerHTML = list.length ? list.map((e) => `
    <li data-id="${e.id}">
      <span class="score ${esc(e.priority_level)}" title="${esc(e.priority_level)}">${Math.round(e.priority)}</span>
      <span><b>${esc(e.damage_type)}</b> <span class="sev ${esc(e.severity)}">${esc(e.severity)}</span><br>
      <span class="meta">${esc(e.area)} · ${e.report_count} report(s) · ${e.nearby} nearby · #${e.id}</span></span>
    </li>`).join("") : "<p class='hint'>No open hazards for these filters.</p>";
  $("priorityList").querySelectorAll("li").forEach((li) => li.addEventListener("click", () => focusEvent(+li.dataset.id)));
}

function drawTable() {
  const k = state.sortKey, dir = state.sortAsc ? 1 : -1;
  const rows = [...state.events].sort((a, b) => (a[k] > b[k] ? 1 : a[k] < b[k] ? -1 : 0) * dir);
  $("recCount").textContent = `(${rows.length})`;
  document.querySelector("#recTable tbody").innerHTML = rows.map((e) => `
    <tr data-id="${e.id}"><td>${e.id}</td><td>${esc(e.damage_type)}</td>
    <td><span class="sev ${esc(e.severity)}">${esc(e.severity)}</span></td><td>${(e.confidence * 100).toFixed(0)}%</td>
    <td>${esc(e.area)}</td><td>${esc(e.status)}</td><td>${e.report_count}</td><td>${e.priority}</td>
    <td>${esc(e.data_source)}</td><td>${esc(e.last_reported || e.timestamp)}</td></tr>`).join("");
}
document.querySelectorAll("#recTable th").forEach((th) => th.addEventListener("click", () => {
  const k = th.dataset.k;
  state.sortAsc = state.sortKey === k ? !state.sortAsc : false;
  state.sortKey = k;
  drawTable();
}));
document.querySelector("#recTable tbody").addEventListener("click", (ev) => {
  const tr = ev.target.closest("tr");
  if (tr) focusEvent(+tr.dataset.id);
});

function drawRepairs(list) {
  const thumb = (p) => p ? `<a href="/media/${esc(p)}" target="_blank" rel="noopener"><img src="/media/${esc(p)}" alt=""></a>` : "-";
  document.querySelector("#repTable tbody").innerHTML = list.length ? list.map((e) => `
    <tr><td>${e.id}</td><td>${esc(e.damage_type)}</td><td>${esc(e.area)}</td><td>${esc(e.timestamp)}</td>
    <td>${esc(e.repaired_at || e.updated_at || "-")}</td><td>${esc(e.repair_method || "-")}</td>
    <td>${thumb(e.image_path)}</td><td>${thumb(e.repair_image)}</td></tr>`).join("")
    : `<tr><td colspan="8">No repairs verified yet.</td></tr>`;
}

/* ---------------- data loading ---------------- */
async function refresh() {
  const qs = queryString();
  const [det, stats, prio, reps] = await Promise.all([
    fetch(`/api/detections?${qs}`).then((r) => r.json()),
    fetch(`/api/stats?${qs}`).then((r) => r.json()),
    fetch(`/api/priority?limit=10&${qs}`).then((r) => r.json()),
    fetch("/api/repairs").then((r) => r.json()),
  ]);
  drawRepairs(reps.repairs);
  state.events = det.detections;
  drawMap(state.events);
  drawTiles(stats);
  drawCharts(stats);
  drawPriority(prio.priority);
  drawTable();
  $("btnCsv").href = `/api/export.csv?${qs}`;
  $("btnGeo").href = `/api/export.geojson?${qs}`;
}

function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

/* ---------------- layers & auto refresh ---------------- */
$("lyrMarkers").addEventListener("change", (e) => e.target.checked ? markerLayer.addTo(map) : map.removeLayer(markerLayer));
$("lyrHeat").addEventListener("change", (e) => {
  if (e.target.checked) { heatLayer.addTo(map); heatLayer.setLatLngs(state.heatPoints || []); }
  else map.removeLayer(heatLayer);
});
let timer = null;
$("autoRefresh").addEventListener("change", (e) => {
  clearInterval(timer);
  if (e.target.checked) timer = setInterval(() => { if (!map._popup || !map._popup.isOpen()) refresh(); }, 5000);
});
$("btnReset").addEventListener("click", () => {
  document.querySelectorAll("#fType input, #fSeverity input").forEach((b) => (b.checked = true));
  ["fStatus", "fSource", "fArea", "fFrom", "fTo", "fQ"].forEach((id) => ($(id).value = ""));
  refresh();
});

/* ---------------- report damage (upload + detection) ---------------- */
let accCircle = null;
let locSource = "picked on map";

function setLocStatus(msg, cls) { $("locStatus").textContent = msg; $("locStatus").className = "locstatus " + (cls || ""); }

let verifyHazardId = null;  // set while re-checking one hazard with "Verify repair"

function showReport(on, hazard) {
  verifyHazardId = on && hazard ? hazard.id : null;
  $("reportView").hidden = !on;
  $("priorityView").hidden = on;
  document.body.classList.toggle("reporting", on);
  state.picking = on;
  $("map").classList.toggle("picking", on);
  if (!on) {
    if (pickMarker) { map.removeLayer(pickMarker); pickMarker = null; }
    if (accCircle) { map.removeLayer(accCircle); accCircle = null; }
    return;
  }
  $("reportResult").innerHTML = "";
  $("reportForm").reset();
  $("rLat").value = $("rLng").value = "";
  setLocStatus("");
  $("verifyNote").hidden = !hazard;
  $("reportTitle").textContent = hazard ? "Verify repair with a new photo" : "Report road damage";
  if (hazard) {
    $("verifyNote").innerHTML = `Upload a fresh photo of <b>${esc(hazard.damage_type)} #${hazard.id}</b> (${esc(hazard.area)}).
      If the AI no longer finds this ${esc(hazard.damage_type.toLowerCase())}, it is marked repaired and removed from the map.
      Weak detections (below ${Math.round((state.meta.repair_conf || 0.5) * 100)}% confidence, typical of a fresh repair patch)
      are ignored. If the damage is still there, it stays and its report count goes up.`;
    setPick(hazard.latitude, hazard.longitude, "hazard location");
    map.setView([hazard.latitude, hazard.longitude], 17);
  }
}

function setPick(lat, lng, source, accuracy) {
  locSource = source || "picked on map";
  $("rLat").value = (+lat).toFixed(7);
  $("rLng").value = (+lng).toFixed(7);
  if (pickMarker) pickMarker.setLatLng([lat, lng]);
  else pickMarker = L.marker([lat, lng], { draggable: true }).addTo(map)
    .on("dragend", (ev) => { const p = ev.target.getLatLng(); setPick(p.lat, p.lng, "adjusted on map"); });
  pickMarker.bindTooltip(`Photo location (${locSource}) - drag to adjust`);
  if (accCircle) { map.removeLayer(accCircle); accCircle = null; }
  if (accuracy) accCircle = L.circle([lat, lng], { radius: accuracy, color: SERIES, weight: 1, fillOpacity: 0.08 }).addTo(map);
}

map.on("click", (e) => {
  if (!state.picking) return;
  setPick(e.latlng.lat, e.latlng.lng, "picked on map");
  setLocStatus(`Location set by clicking the map: ${e.latlng.lat.toFixed(6)}, ${e.latlng.lng.toFixed(6)}`, "ok");
});
$("btnReport").addEventListener("click", () => showReport(true));

/* ---------------- phones: menu button, collapsible filters, floating Report button ---------------- */
const isPhone = () => window.matchMedia("(max-width: 700px)").matches;
function toggleOpen(btn, box, open) {
  box.classList.toggle("open", open);
  btn.setAttribute("aria-expanded", open ? "true" : "false");
}
$("btnMenu").addEventListener("click", () =>
  toggleOpen($("btnMenu"), $("topActions"), !$("topActions").classList.contains("open")));
$("btnFilters").addEventListener("click", () =>
  toggleOpen($("btnFilters"), $("filtersPanel"), !$("filtersPanel").classList.contains("open")));
$("fabReport").addEventListener("click", () => {
  showReport(true);
  $("reportView").scrollIntoView({ behavior: "smooth", block: "start" });
});
$("btnReport").addEventListener("click", () => {
  toggleOpen($("btnMenu"), $("topActions"), false);
  if (isPhone()) $("reportView").scrollIntoView({ behavior: "smooth", block: "start" });
});
window.addEventListener("resize", () => map.invalidateSize());
$("btnCancel").addEventListener("click", () => showReport(false));

function useDeviceLocation(auto) {
  if (!window.isSecureContext) {
    setLocStatus("Device GPS only works on http://localhost or an https:// address (see README: python app.py --https). Click the exact spot on the map instead.", "warn");
    return;
  }
  if (!navigator.geolocation) return setLocStatus("This browser cannot share its location. Click the map instead.", "warn");
  setLocStatus("Getting your GPS location…", "");
  navigator.geolocation.getCurrentPosition(
    (p) => {
      const { latitude, longitude, accuracy } = p.coords;
      setPick(latitude, longitude, "device GPS", accuracy);
      map.setView([latitude, longitude], 17);
      const acc = Math.round(accuracy);
      setLocStatus(`Device GPS: ${latitude.toFixed(6)}, ${longitude.toFixed(6)} (±${acc} m).` +
        (acc > 50 ? " Low accuracy (laptops guess from Wi-Fi) - drag the pin to the exact spot." : ""), acc > 50 ? "warn" : "ok");
    },
    (err) => setLocStatus((auto ? "Photo has no GPS and " : "") + `device location failed (${err.message}). Click the exact spot on the map.`, "warn"),
    { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 });
}
$("btnMyLoc").addEventListener("click", () => useDeviceLocation(false));

/* When a photo is chosen, read its GPS straight away so the user sees where it will be saved. */
$("rImage").addEventListener("change", async () => {
  const file = $("rImage").files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append("image", file);
  setLocStatus("Reading GPS from photo…");
  try {
    const r = await fetch("/api/photo-gps", { method: "POST", body: fd }).then((x) => x.json());
    if (r.gps) {
      setPick(r.gps.lat, r.gps.lon, "photo GPS (EXIF)", r.gps.accuracy_m);
      map.setView([r.gps.lat, r.gps.lon], 17);
      setLocStatus(`Location from photo GPS: ${r.gps.lat.toFixed(6)}, ${r.gps.lon.toFixed(6)}` +
        (r.gps.accuracy_m ? ` (±${r.gps.accuracy_m} m)` : "") + (r.gps.taken_at ? `, taken ${r.gps.taken_at}` : ""), "ok");
    } else if ($("verifyNote").hidden) {
      useDeviceLocation(true);
    } else {
      setLocStatus("Photo has no GPS - using the hazard's location. Drag the pin if needed.", "warn");
    }
  } catch (e) { setLocStatus("Could not read the photo's GPS. Click the map to set the location.", "warn"); }
});
function alertResult(msg, isErr) { $("reportResult").innerHTML = `<p class="${isErr ? "err" : "ok"}">${esc(msg)}</p>`; }

$("reportForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const file = $("rImage").files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append("image", file);
  if ($("rLat").value && $("rLng").value) {
    fd.append("latitude", $("rLat").value); fd.append("longitude", $("rLng").value); fd.append("location_source", locSource);
  }
  if (verifyHazardId) fd.append("verify_hazard_id", verifyHazardId);
  $("btnDetect").disabled = true;
  $("btnDetect").textContent = "Detecting…";
  try {
    const res = await fetch("/api/detect", { method: "POST", body: fd });
    const r = await res.json();
    if (!res.ok) return alertResult(r.error || "Upload failed", true);
    const items = r.detections.map((d) => `<li>${esc(d.damage_type)} - <span class="sev ${d.severity}">${d.severity}</span> (${(d.confidence * 100).toFixed(0)}%)</li>`).join("");
    const merged = r.saved.filter((s) => s.merged_with_existing).length;
    const loc = r.location ? `${r.location.map((x) => x.toFixed(6)).join(", ")} (${esc(r.location_source)})` : "";
    const ignored = (r.ignored_low_confidence || []).length;
    let html = r.detections.length
      ? `<p class="ok"><b>${r.detections.length} possible damage(s) found</b> by ${esc(r.engine_label)}.</p><ul>${items}</ul>`
      : `<p class="ok"><b>No damage found</b> by ${esc(r.engine_label)}.</p>`;
    if (ignored) html += `<p class="hint">${ignored} weak detection(s) below ${Math.round(r.repair_conf * 100)}% confidence were
      ignored, because this spot already has an open report and a fresh repair patch often looks like this to the AI.</p>`;
    if (r.saved.length) html += `<p class="ok">Saved at ${loc}${merged ? `; ${merged} merged with an existing report at this spot (still not repaired)` : ""}.</p>`;
    if (r.auto_repaired.length) {
      html += `<div class="repaired-msg">&#10004; <b>Repair verified by AI.</b> ${r.auto_repaired.map((h) =>
            `${esc(h.damage_type)} #${h.id} (${h.distance_m} m away)`).join(", ")} marked <b>Repaired</b> and removed from the map. See Repair history.</div>`;
    } else if (r.repair_needs_official) {
      html += r.looks_repaired && r.looks_repaired.length
        ? `<p class="hint">Thank you. This looks repaired (${r.looks_repaired.map((h) => `${esc(h.damage_type)} #${h.id}`).join(", ")}),
           but only a municipal official can mark a hazard as repaired, so nothing was changed.</p>`
        : `<p class="hint">Thank you. Only a municipal official can mark a hazard as repaired, so nothing was changed.</p>`;
    } else if (!r.saved.length) {
      html += `<p class="hint">No open hazard within ${r.verify_radius_m} m of ${loc}, so nothing was changed.</p>`;
    }
    if (r.engine === "heuristic") html += `<p class="hint">&#9888; This result is from the rule-based demo detector, which is often wrong on
      real photos. If the type is wrong, correct it in the marker's popup. For real AI detection, train the YOLO model
      (notebooks/train_on_colab.ipynb, README section 6).</p>`;
    if (r.privacy_blurred) html += `<p class="hint">&#128274; ${r.privacy_blurred} face(s) or number plate(s) were blurred for privacy before saving.</p>`;
    html += `<a href="${r.annotated_image}" target="_blank" rel="noopener"><img src="${r.annotated_image}?t=${Date.now()}" alt="annotated result"></a>`;
    $("reportResult").innerHTML = html;
    await refresh();
    if (r.saved.length) focusEvent(r.saved[0].id);
  } catch (e) {
    alertResult("Upload failed: " + e, true);
  } finally {
    $("btnDetect").disabled = false;
    $("btnDetect").textContent = "Run detection & save";
  }
});

/* ---------------- start ---------------- */
(async function init() {
  state.meta = await fetch("/api/meta").then((r) => r.json());
  const d = state.meta.detector;
  $("engineBadge").textContent = d.engine !== "heuristic" ? `detector: ${d.label}` : "detector: demo CV (no trained model)";
  $("engineBadge").title = d.label + (d.reason ? ` - ${d.reason}` : "");
  $("verifyRadius").textContent = state.meta.verify_radius_m;
  buildFilters(state.meta);
  await refresh();
})();
