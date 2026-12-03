// map.js - draws the live campus map in the hero and keeps every stop's colour in step with the
// live camera cards (it reads the cards the dashboard already updates, so it adds no extra requests).
// Works with or without animation; motion.js only adds the "route drawing" effect on top.
(function () {
  "use strict";
  const svg = document.getElementById("campus-map");
  const data = document.getElementById("map-stops");
  if (!svg || !data) return;

  let stops = [];
  try { stops = JSON.parse(data.textContent || "[]").slice(0, 6); } catch (e) { stops = []; }
  if (!stops.length) return;

  const NS = "http://www.w3.org/2000/svg";
  const el = (tag, attrs, parent) => {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, v);
    if (parent) parent.appendChild(node);
    return node;
  };

  // Fixed, hand-picked spots so the route zig-zags nicely across the map.
  const SPOTS = [[78, 300], [190, 150], [300, 262], [418, 118], [446, 310], [236, 352]];
  const points = stops.map((_, i) => SPOTS[i]);

  // Smooth curve through the points (Catmull-Rom turned into Bezier curves).
  function smoothPath(pts) {
    if (pts.length === 1) return `M${pts[0][0]},${pts[0][1]}`;
    let d = `M${pts[0][0]},${pts[0][1]}`;
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[i - 1] || pts[i], p1 = pts[i], p2 = pts[i + 1], p3 = pts[i + 2] || p2;
      const c1 = [p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6];
      const c2 = [p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6];
      d += ` C${c1[0].toFixed(1)},${c1[1].toFixed(1)} ${c2[0].toFixed(1)},${c2[1].toFixed(1)} ${p2[0]},${p2[1]}`;
    }
    return d;
  }

  // Soft contour rings in the background (our "terrain").
  const terrain = el("g", { class: "map-terrain" }, svg);
  [[260, 220, 230, 150], [260, 220, 170, 108], [260, 220, 110, 68], [120, 110, 70, 40], [430, 330, 60, 34]].forEach(
    ([cx, cy, rx, ry]) => el("ellipse", { cx, cy, rx, ry }, terrain));

  const d = smoothPath(points);
  el("path", { d, class: "map-route-base" }, svg);
  const route = el("path", { d, class: "map-route", id: "map-route" }, svg);
  el("circle", { r: 5, class: "map-traveller", id: "map-traveller", cx: points[0][0], cy: points[0][1] }, svg);

  const nodes = stops.map((stop, i) => {
    const [x, y] = points[i];
    const g = el("g", { class: "map-stop", transform: `translate(${x},${y})`, "data-level": stop.camera ? "offline" : "plain" }, svg);
    el("circle", { r: 24, class: "stop-halo" }, g);
    el("circle", { r: 11, class: "stop-ring" }, g);
    el("circle", { r: 5.5, class: "stop-core" }, g);
    const left = x > 380;
    const name = el("text", { x: left ? -20 : 20, y: -3, class: "stop-name", "text-anchor": left ? "end" : "start" }, g);
    name.textContent = stop.name;
    const sub = el("text", { x: left ? -20 : 20, y: 15, class: "stop-sub", "text-anchor": left ? "end" : "start" }, g);
    sub.textContent = stop.camera ? "Connecting…" : "No camera";
    if (stop.camera) {
      g.classList.add("is-link");
      g.setAttribute("tabindex", "0");
      g.setAttribute("role", "button");
      g.setAttribute("aria-label", `Show the live ${stop.name} camera`);
      const open = () => showCard(stop.id);
      g.addEventListener("click", open);
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
    }
    return { stop, g, sub };
  });

  function showCard(id) {
    const card = document.querySelector(`.card[data-zone="${CSS.escape(id)}"]`);
    if (!card) return;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (window.smartCampus && window.smartCampus.goTo) window.smartCampus.goTo(card, { offset: -110 });
    else card.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "center" });
    card.classList.remove("is-spotlight");
    void card.offsetWidth;
    card.classList.add("is-spotlight");
    setTimeout(() => card.classList.remove("is-spotlight"), 2200);
  }

  const LABEL = { low: "Calm", medium: "Getting busy", high: "Crowded", offline: "Camera offline" };

  function sync() {
    for (const { stop, g, sub } of nodes) {
      if (!stop.camera) continue;
      const card = document.querySelector(`.card[data-zone="${CSS.escape(stop.id)}"]`);
      if (!card) continue;
      const level = card.dataset.level || "offline";
      const pct = (card.querySelector(".ring-pct") || {}).textContent || "";
      if (g.getAttribute("data-level") !== level) g.setAttribute("data-level", level);
      const text = level === "offline" ? LABEL.offline : `${LABEL[level] || level}${/\d/.test(pct) ? " · " + pct.trim() : ""}`;
      if (sub.textContent !== text) sub.textContent = text;
    }
  }
  sync();
  setInterval(sync, 1000);
})();
