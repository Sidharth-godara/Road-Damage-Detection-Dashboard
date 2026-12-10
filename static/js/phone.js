/* phone.js - Phone Sensor Mode.
 * Reads the phone's accelerometer (DeviceMotion API) and GPS (Geolocation API).
 * A sudden jolt above the threshold is treated as a road hazard and POSTed to
 * /api/detections with data_source = "live_sensor" (same endpoint the bus simulator uses).
 * Jolt = | |acceleration including gravity| - 9.81 |, so it works whatever way the phone is held.
 */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const G = 9.81;
  const COOLDOWN_MS = 2500;   // at most one report every 2.5 s
  const PEAK_WINDOW_MS = 300; // after crossing the threshold, keep the biggest value for 0.3 s
  const MIN_SPEED_KMH = 5;

  let running = false, watchId = null, wakeLock = null;
  let pos = null;                // last GPS fix
  let lastSent = -Infinity, sentCount = 0;
  let peak = null;               // {value, until}
  const samples = [];            // for the chart

  if (!window.isSecureContext) $("secureWarn").hidden = false;

  const threshold = () => parseFloat($("inThr").value);
  $("inThr").addEventListener("input", () => { $("thrVal").textContent = threshold().toFixed(1); });

  function setStatus(text, cls) { const s = $("status"); s.textContent = text; s.className = cls || ""; }

  /* ---------------- start / stop ---------------- */
  $("btnStart").addEventListener("click", async () => { running ? stop() : start(); });

  async function start() {
    if (!window.isSecureContext) { setStatus("Needs https:// (see red box)", "bad"); return; }
    if (!("DeviceMotionEvent" in window)) { setStatus("This browser has no motion sensor access", "bad"); return; }
    // iPhone / iPad: motion needs an explicit permission tap (iOS 13+)
    if (typeof DeviceMotionEvent.requestPermission === "function") {
      try {
        const r = await DeviceMotionEvent.requestPermission();
        if (r !== "granted") { setStatus("Motion permission denied", "bad"); return; }
      } catch (e) { setStatus("Motion permission error: " + e.message, "bad"); return; }
    }
    window.addEventListener("devicemotion", onMotion);
    if ("geolocation" in navigator) {
      watchId = navigator.geolocation.watchPosition(onGps, onGpsError,
        { enableHighAccuracy: true, maximumAge: 1000, timeout: 20000 });
    } else { setStatus("No GPS in this browser", "bad"); }
    try { if ("wakeLock" in navigator) wakeLock = await navigator.wakeLock.request("screen"); } catch (_) { /* optional */ }
    running = true;
    $("btnStart").textContent = "■ Stop sensing";
    $("btnStart").classList.add("stop");
    setStatus(pos ? "Sensing" : "Sensing - waiting for GPS", pos ? "ok" : "mid");
    // If no motion events arrive the sensor is blocked (e.g. iOS setting off)
    setTimeout(() => { if (running && samples.length === 0) setStatus("No motion data - allow Motion & Orientation access", "bad"); }, 3000);
  }

  function stop() {
    running = false;
    window.removeEventListener("devicemotion", onMotion);
    if (watchId !== null) navigator.geolocation.clearWatch(watchId);
    watchId = null;
    if (wakeLock) { wakeLock.release().catch(() => {}); wakeLock = null; }
    $("btnStart").textContent = "▶ Start sensing";
    $("btnStart").classList.remove("stop");
    setStatus("Stopped");
  }

  document.addEventListener("visibilitychange", async () => {
    if (running && document.visibilityState === "visible" && "wakeLock" in navigator) {
      try { wakeLock = await navigator.wakeLock.request("screen"); } catch (_) { /* optional */ }
    }
  });

  /* ---------------- GPS ---------------- */
  function onGps(p) {
    pos = p.coords;
    $("vAcc").textContent = "±" + Math.round(pos.accuracy) + " m";
    $("vSpeed").textContent = pos.speed != null && !isNaN(pos.speed) ? Math.round(pos.speed * 3.6) + " km/h" : "-";
    $("vPos").textContent = pos.latitude.toFixed(6) + ", " + pos.longitude.toFixed(6);
    if (running) setStatus("Sensing", "ok");
  }
  function onGpsError(e) {
    const msg = e.code === 1 ? "Location permission denied" : e.code === 3 ? "GPS timeout - go near a window/outside" : "GPS error";
    setStatus(msg, "bad");
  }

  /* ---------------- accelerometer ---------------- */
  function onMotion(ev) {
    let jolt = null;
    const ag = ev.accelerationIncludingGravity;
    if (ag && ag.x != null) {
      jolt = Math.abs(Math.hypot(ag.x, ag.y, ag.z) - G);
    } else if (ev.acceleration && ev.acceleration.x != null) {
      const a = ev.acceleration;
      jolt = Math.hypot(a.x, a.y, a.z);
    }
    if (jolt == null) return;
    const now = performance.now();
    samples.push(jolt);
    if (samples.length > 260) samples.shift();

    if (peak) {
      peak.value = Math.max(peak.value, jolt);
      if (now >= peak.until) { const v = peak.value; peak = null; report(v, false); }
    } else if (jolt >= threshold() && now - lastSent > COOLDOWN_MS) {
      peak = { value: jolt, until: now + PEAK_WINDOW_MS };
    }
  }

  // update the number / chart ~10x a second (not on every sensor event)
  setInterval(() => {
    if (!samples.length) return;
    const recent = samples.slice(-6);
    $("vJolt").textContent = Math.max(...recent).toFixed(1);
    drawChart();
  }, 100);

  function drawChart() {
    const c = $("chart"), ctx = c.getContext("2d"), w = c.width, h = c.height, max = 15;
    ctx.clearRect(0, 0, w, h);
    const ty = h - (threshold() / max) * h;
    ctx.strokeStyle = "#dc3c3d"; ctx.setLineDash([5, 4]); ctx.beginPath(); ctx.moveTo(0, ty); ctx.lineTo(w, ty); ctx.stroke();
    ctx.setLineDash([]); ctx.strokeStyle = "#8fb8ff"; ctx.lineWidth = 2; ctx.beginPath();
    samples.forEach((v, i) => {
      const x = (i / 259) * w, y = h - (Math.min(v, max) / max) * h;
      i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
    });
    ctx.stroke();
  }

  /* ---------------- classify + send ---------------- */
  function classify(jolt) {
    // same rule as scripts/bus_simulator.py
    const severity = jolt >= 8 ? "High" : jolt >= 5 ? "Medium" : "Low";
    const damage_type = jolt >= 5 ? "Pothole" : "Rough Road";
    const confidence = Math.min(0.95, 0.45 + jolt / 20);
    return { severity, damage_type, confidence: Math.round(confidence * 100) / 100 };
  }

  async function report(jolt, isTest) {
    if (!pos) { setStatus("Jolt seen but no GPS fix yet", "mid"); return; }
    const speedKmh = pos.speed != null && !isNaN(pos.speed) ? pos.speed * 3.6 : null;
    if (!isTest && $("inMove").checked && (speedKmh === null || speedKmh < MIN_SPEED_KMH)) return;
    lastSent = performance.now();
    const c = classify(jolt);
    const name = ($("inName").value || "Phone-1").trim().slice(0, 40);
    const body = {
      latitude: pos.latitude, longitude: pos.longitude,
      damage_type: c.damage_type, severity: c.severity, confidence: c.confidence,
      data_source: "live_sensor", bus_id: "📱 " + name,
      notes: (isTest ? "TEST from phone. " : "") + "Phone IMU jolt " + jolt.toFixed(1) + " m/s², GPS ±" +
             Math.round(pos.accuracy) + " m" + (speedKmh !== null ? ", " + Math.round(speedKmh) + " km/h" : ""),
    };
    try {
      const r = await fetch("/api/detections", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || r.status);
      sentCount++;
      $("vSent").textContent = sentCount;
      addLog(c, jolt, data.merged_with_existing, data.detection && data.detection.id);
      if (navigator.vibrate) navigator.vibrate(120);
    } catch (e) {
      setStatus("Could not reach dashboard: " + e.message, "bad");
    }
  }

  function addLog(c, jolt, merged, id) {
    const ul = $("log");
    if (sentCount === 1) ul.innerHTML = "";
    const li = document.createElement("li");
    const t = new Date().toLocaleTimeString();
    li.innerHTML = `<span class="sev ${c.severity}">${c.severity}</span> ${c.damage_type} · ${jolt.toFixed(1)} m/s² · ${t}` +
      ` <small>${merged ? "(same spot, count +1)" : "#" + id}</small>`;
    ul.prepend(li);
  }

  $("btnTest").addEventListener("click", () => {
    if (!pos) {
      if (!window.isSecureContext) { setStatus("Needs https:// (see red box)", "bad"); return; }
      setStatus("Getting GPS…", "mid");
      navigator.geolocation.getCurrentPosition((p) => { onGps(p); report(6, true); }, onGpsError,
        { enableHighAccuracy: true, timeout: 20000 });
      return;
    }
    report(6, true);
  });
})();
