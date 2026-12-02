/* Reusable Smart Wait quiet alerts (English only, memory-only, works over plain HTTP on phones too). */
window.SmartWait = (() => {
  const THRESHOLD_PERCENT = 30;
  const STEADY_MS = 15000;
  const EXPIRY_MS = 60 * 60 * 1000;

  const alerts = new Map(); // zoneId -> { zoneId, zoneName, threshold, expiresAt, quietSince }
  let cfg = { bannerEl: null, listEl: null, onFire: null };
  let audioCtx = null;

  function playChime() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!audioCtx) audioCtx = new Ctx();
      if (audioCtx.state === "suspended") audioCtx.resume();
      const now = audioCtx.currentTime;
      [587.33, 880].forEach((freq, i) => {
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = "sine";
        osc.frequency.value = freq;
        gain.gain.setValueAtTime(0.001, now + i * 0.16);
        gain.gain.exponentialRampToValueAtTime(0.18, now + i * 0.16 + 0.03);
        gain.gain.exponentialRampToValueAtTime(0.001, now + i * 0.16 + 0.45);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start(now + i * 0.16);
        osc.stop(now + i * 0.16 + 0.48);
      });
    } catch (e) { /* audio not unlocked yet */ }
  }

  function syncButtons() {
    for (const btn of document.querySelectorAll("[data-wait-zone]")) {
      const active = alerts.has(btn.dataset.waitZone);
      btn.classList.toggle("active", active);
      btn.textContent = active ? "Watching (<30%) \u00b7 Click to cancel" : "Notify me when quiet (<30%)";
    }
  }

  function renderList() {
    if (!cfg.listEl) return;
    cfg.listEl.innerHTML = "";
    if (!alerts.size) {
      cfg.listEl.classList.add("hidden");
      return;
    }
    cfg.listEl.classList.remove("hidden");
    const now = Date.now();
    for (const a of alerts.values()) {
      const mins = Math.max(1, Math.ceil((a.expiresAt - now) / 60000));
      const chip = document.createElement("div");
      chip.className = "wait-chip";
      const label = document.createElement("span");
      label.textContent = `Quiet watch: ${a.zoneName} (<30%, ${mins}m left)`;
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "wait-cancel";
      cancel.textContent = "Cancel";
      cancel.addEventListener("click", () => remove(a.zoneId));
      chip.appendChild(label);
      chip.appendChild(cancel);
      cfg.listEl.appendChild(chip);
    }
  }

  function showBanner(text) {
    if (!cfg.bannerEl) return;
    cfg.bannerEl.innerHTML = "";
    const span = document.createElement("span");
    span.textContent = text;
    const close = document.createElement("button");
    close.type = "button";
    close.className = "wait-dismiss";
    close.textContent = "Dismiss";
    close.addEventListener("click", dismissBanner);
    cfg.bannerEl.appendChild(span);
    cfg.bannerEl.appendChild(close);
    cfg.bannerEl.classList.remove("hidden");
  }

  function dismissBanner() {
    if (cfg.bannerEl) cfg.bannerEl.classList.add("hidden");
  }

  function add(zoneId, zoneName) {
    if (!zoneId) return;
    playChime(); // Unlock Web Audio during the user's click/tap
    alerts.set(zoneId, {
      zoneId,
      zoneName: zoneName || zoneId,
      threshold: THRESHOLD_PERCENT,
      expiresAt: Date.now() + EXPIRY_MS,
      quietSince: null,
    });
    syncButtons();
    renderList();
  }

  function remove(zoneId) {
    alerts.delete(zoneId);
    syncButtons();
    renderList();
  }

  function update(zones) {
    if (!alerts.size || !Array.isArray(zones)) return;
    const now = Date.now();
    const byId = new Map(zones.map((z) => [z.id, z]));
    let changed = false;

    for (const [id, alert] of Array.from(alerts.entries())) {
      if (now >= alert.expiresAt) {
        alerts.delete(id);
        changed = true;
        continue;
      }
      const z = byId.get(id);
      if (z && z.online && z.percent < alert.threshold) {
        if (!alert.quietSince) alert.quietSince = now;
        if (now - alert.quietSince >= STEADY_MS) {
          alerts.delete(id);
          changed = true;
          const msg = `${z.name} is quiet now, with ${z.count} of ${z.capacity} people.`;
          showBanner(msg);
          playChime();
          fetch('/api/alert', { method: 'POST' }).catch(() => {});
          if (cfg.onFire) cfg.onFire(msg);
        }
      } else {
        alert.quietSince = null;
      }
    }
    if (changed) syncButtons();
    renderList();
  }

  function init(options) {
    cfg = Object.assign(cfg, options || {});
    for (const btn of document.querySelectorAll("[data-wait-zone]")) {
      btn.addEventListener("click", () => {
        const id = btn.dataset.waitZone;
        if (alerts.has(id)) remove(id);
        else add(id, btn.dataset.waitName);
      });
    }
    syncButtons();
    renderList();
  }

  function notify(text, alsoSpeak = true) {
    if (!text) return;
    showBanner(text);
    playChime();
    if (alsoSpeak && cfg.onFire) cfg.onFire(text);
  }

  return { init, add, remove, update, notify, dismissBanner };
})();
