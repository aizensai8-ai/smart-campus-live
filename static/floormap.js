// floormap.js - the "Find a room" map. Draws the campus grounds and each floor of the main block from campus_map.json
// (sent in the page), lets people search a room or a building or tap one, and draws a dotted walking route: from the
// Main Gate on the campus view, from the main entrance / nearest stairs inside the main block. Buildings with a live
// camera (Library, Canteen) glow with the same crowd level as their live card.
// Plain SVG, no map library, no requests: works offline. Other scripts can call window.FloorMap.show("Lab 208").
(function () {
  "use strict";
  const svg = document.getElementById("fm-svg");
  const dataEl = document.getElementById("floor-map-data");
  if (!svg || !dataEl) return;
  let MAP = null;
  try { MAP = JSON.parse(dataEl.textContent || "null"); } catch (e) { MAP = null; }
  if (!MAP || !MAP.floors || !MAP.floors.length) return;

  const NS = "http://www.w3.org/2000/svg";
  const el = (tag, attrs, parent) => {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, v);
    (parent || svg).appendChild(node);
    return node;
  };

  // Building outline (viewBox 660 x 440): a ring of rooms around an open courtyard, corridor on the inside.
  const X0 = 82, Y0 = 40, X1 = 578, Y1 = 372, T = 64, GAP = 14;
  const CX0 = X0 + T + GAP, CX1 = X1 - T - GAP, CY0 = Y0 + T + GAP, CY1 = Y1 - T - GAP;
  const W = CX1 - CX0, H = CY1 - CY0, PERIM = 2 * (W + H);
  const SIDE_TEXT = { back: "back side, across the courtyard from the entrance", front: "front side, the entrance side",
                      left: "left wing", right: "right wing" };

  const lift = document.getElementById("fm-lift");
  const views = document.getElementById("fm-views");
  const section = document.getElementById("find-room");
  const input = document.getElementById("fm-search");
  const results = document.getElementById("fm-results");
  const title = document.getElementById("fm-title");
  const sub = document.getElementById("fm-sub");
  const steps = document.getElementById("fm-steps");
  const scroller = document.getElementById("fm-scroll");
  const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const GROUNDS = MAP.grounds && MAP.grounds.places && MAP.grounds.places.length ? MAP.grounds : null;
  const CAMPUS = -1;          // "floor number" used for the campus grounds view
  let floorIndex = GROUNDS ? CAMPUS : 0;
  let target = null;          // {floor: index (or CAMPUS), name}
  let liveNodes = [];

  // ---------- geometry ----------
  function layout(floor) {
    const rooms = [];
    const place = (list, side) => {
      const total = list.reduce((s, r) => s + (r.size || 1), 0) || 1;
      const horizontal = side === "back" || side === "front";
      const length = horizontal ? X1 - X0 : Y1 - Y0 - 2 * T;
      const start = horizontal ? X0 : Y0 + T;
      let pos = 0;
      list.forEach((r) => {
        const size = length * (r.size || 1) / total;
        let box;
        if (side === "back") box = { x: start + pos, y: Y0, w: size, h: T };
        else if (side === "front") box = { x: start + pos, y: Y1 - T, w: size, h: T };
        else if (side === "left") box = { x: X0, y: start + pos, w: T, h: size };
        else box = { x: X1 - T, y: start + pos, w: T, h: size };
        rooms.push(Object.assign({ name: r.name, type: r.type, also: r.also || [], via: r.via, side }, box));
        pos += size;
      });
    };
    ["back", "front", "left", "right"].forEach((side) => place(floor[side] || [], side));
    return rooms;
  }
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  function door(room) {             // where the room meets the corridor
    if (room.side === "back") return [clamp(room.x + room.w / 2, CX0, CX1), CY0];
    if (room.side === "front") return [clamp(room.x + room.w / 2, CX0, CX1), CY1];
    if (room.side === "left") return [CX0, clamp(room.y + room.h / 2, CY0, CY1)];
    return [CX1, clamp(room.y + room.h / 2, CY0, CY1)];
  }
  function stairSpot(s) {           // [where it is drawn, where it meets the corridor]
    if (s.side === "left") { const y = Y0 + s.at * (Y1 - Y0); return { at: [X0, y], corr: [CX0, clamp(y, CY0, CY1)] }; }
    if (s.side === "right") { const y = Y0 + s.at * (Y1 - Y0); return { at: [X1, y], corr: [CX1, clamp(y, CY0, CY1)] }; }
    const x = X0 + s.at * (X1 - X0);
    return { at: [x, Y1 - T - 18], corr: [clamp(x, CX0, CX1), CY1] };
  }
  function entrance(floor) {
    const lobby = layout(floor).find((r) => r.side === "front" && /lobby|entrance/i.test(r.name + " " + r.also.join(" ")));
    const x = lobby ? lobby.x + lobby.w / 2 : (X0 + X1) / 2;
    return { at: [x, Y1 + 16], corr: [clamp(x, CX0, CX1), CY1] };
  }
  // Distance along the corridor loop, clockwise from the top-left corner
  function loopPos([x, y]) {
    if (Math.abs(y - CY0) < 0.5) return x - CX0;
    if (Math.abs(x - CX1) < 0.5) return W + (y - CY0);
    if (Math.abs(y - CY1) < 0.5) return W + H + (CX1 - x);
    return 2 * W + H + (CY1 - y);
  }
  function loopPoint(t) {
    t = ((t % PERIM) + PERIM) % PERIM;
    if (t <= W) return [CX0 + t, CY0];
    if (t <= W + H) return [CX1, CY0 + t - W];
    if (t <= 2 * W + H) return [CX1 - (t - W - H), CY1];
    return [CX0, CY1 - (t - 2 * W - H)];
  }
  function walk(a, b) {             // shorter way round the corridor: {points, length}
    const t1 = loopPos(a), t2 = loopPos(b);
    const cw = ((t2 - t1) % PERIM + PERIM) % PERIM;
    const dir = cw <= PERIM / 2 ? 1 : -1, length = dir > 0 ? cw : PERIM - cw;
    const corners = [0, W, W + H, 2 * W + H]
      .map((c) => ({ c, k: dir > 0 ? ((c - t1) % PERIM + PERIM) % PERIM : ((t1 - c) % PERIM + PERIM) % PERIM }))
      .filter((o) => o.k > 0.5 && o.k < length - 0.5).sort((p, q) => p.k - q.k);
    return { points: [a, ...corners.map((o) => loopPoint(o.c)), b], length };
  }
  function bestStairs(fromFloor, toFloor, goal) {
    const ground = MAP.floors[0];
    const start = entrance(ground).corr;
    let best = null;
    (MAP.stairs || []).forEach((s) => {
      if (!s.floors.includes(fromFloor.id) || !s.floors.includes(toFloor.id)) return;
      const spot = stairSpot(s);
      const cost = walk(start, spot.corr).length + walk(spot.corr, goal).length;
      if (!best || cost < best.cost) best = { stairs: s, cost };
    });
    return best && best.stairs;
  }
  function roadPath(fromId, toId) { // shortest way along the campus roads (Dijkstra over a few dozen points)
    const nodes = GROUNDS.nodes, next = {}, dist = {}, prev = {}, left = new Set(Object.keys(nodes));
    GROUNDS.roads.forEach(([a, b]) => { (next[a] = next[a] || []).push(b); (next[b] = next[b] || []).push(a); });
    left.forEach((k) => { dist[k] = Infinity; });
    dist[fromId] = 0;
    while (left.size) {
      let u = null;
      left.forEach((k) => { if (u === null || dist[k] < dist[u]) u = k; });
      if (dist[u] === Infinity || u === toId) break;
      left.delete(u);
      (next[u] || []).forEach((v) => {
        const d = dist[u] + Math.hypot(nodes[u][0] - nodes[v][0], nodes[u][1] - nodes[v][1]);
        if (d < dist[v]) { dist[v] = d; prev[v] = u; }
      });
    }
    if (!(dist[toId] < Infinity)) return null;
    const path = [toId];
    while (path[0] !== fromId) path.unshift(prev[path[0]]);
    return path.map((k) => nodes[k]);
  }

  // ---------- live crowd glow (read from the live camera cards the dashboard already keeps up to date) ----------
  const LIVE_WORDS = { low: "Calm", medium: "Getting busy", high: "Crowded", offline: "Camera offline" };
  const LIVE_SHORT = { low: "CALM", medium: "BUSY", high: "CROWDED", offline: "OFFLINE" };
  function liveState(zone) {
    if (!zone || document.body.classList.contains("live-parked")) return null;      // live cameras switched off
    const card = document.querySelector(`.card[data-zone="${CSS.escape(zone)}"]`);
    if (!card) return null;
    const level = LIVE_WORDS[card.dataset.level] ? card.dataset.level : "offline";
    const pct = (((card.querySelector(".ring-pct") || {}).textContent || "").match(/\d+\s*%?/) || [""])[0].replace(/\s/g, "");
    const shown = level !== "offline" && pct ? (pct.endsWith("%") ? pct : pct + "%") : "";
    return { level, long: LIVE_WORDS[level] + (shown ? ` (${shown} full)` : ""), short: LIVE_SHORT[level] + (shown ? " " + shown : "") };
  }
  function syncLive() {
    liveNodes.forEach(({ els, label, zone }) => {
      const s = liveState(zone);
      if (!s) return;
      els.forEach((node) => { if (node.getAttribute("data-level") !== s.level) node.setAttribute("data-level", s.level); });
      if (label && label.textContent !== "● " + s.short) label.textContent = "● " + s.short;
    });
  }

  // ---------- drawing ----------
  function wrap(name, width, charWidth) {
    const fit = Math.max(3, Math.floor((width - 8) / charWidth));
    if (name.length <= fit) return [name];
    const lines = [];
    name.split(" ").forEach((word) => {
      const last = lines[lines.length - 1];
      if (last && (last + " " + word).length <= fit) lines[lines.length - 1] = last + " " + word;
      else lines.push(word);
    });
    return lines.slice(0, 3);
  }

  // ---------- campus: a small 3D model of the campus on a slab of earth, seen from the Main Gate side ----------
  // Positions come from campus_map.json (the team's sketch); everything you see here is drawn in code, no images.
  const ICONS = {
    book: '<path d="M-4.6,-3.4 L-0.6,-2.4 L-0.6,3.8 L-4.6,2.8 Z M4.6,-3.4 L0.6,-2.4 L0.6,3.8 L4.6,2.8 Z" fill="currentColor"/>',
    cup: '<path d="M-4.2,-2.2 H2 V0.8 A3.1,3.1 0 0 1 -4.2,0.8 Z" fill="currentColor"/><path d="M2,-1.2 H3.2 A1.6,1.6 0 0 1 3.2,2 H1.6" fill="none" stroke="currentColor" stroke-width="1.2"/><path d="M-2.6,-4.8 v1.4 M-0.6,-4.8 v1.4" stroke="currentColor" stroke-width="1" stroke-linecap="round"/>',
    bed: '<path d="M-5,3.6 V-3.2 M-5,1 H5 V3.6 M-1.2,-0.6 H5 V1" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/><circle cx="-3" cy="-1.2" r="1.4" fill="currentColor"/>',
    gear: '<circle r="2.3" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M0,-5 V-3.5 M0,3.5 V5 M-5,0 H-3.5 M3.5,0 H5 M-3.5,-3.5 L-2.5,-2.5 M2.5,2.5 L3.5,3.5 M-3.5,3.5 L-2.5,2.5 M2.5,-2.5 L3.5,-3.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>',
    shield: '<path d="M0,-5 L4.2,-3.4 V0 C4.2,2.8 2.2,4.4 0,5.4 C-2.2,4.4 -4.2,2.8 -4.2,0 V-3.4 Z" fill="currentColor"/>',
    building: '<path d="M-5,4.6 V-1.6 L0,-5 L5,-1.6 V4.6 Z" fill="currentColor"/><rect class="fm-icon-cut" x="-1.2" y="1.2" width="2.4" height="3.4"/>',
    school: '<path d="M-5.4,-1.2 L0,-4.2 L5.4,-1.2 L0,1.8 Z" fill="currentColor"/><path d="M-3.2,0.4 V2.8 Q0,4.8 3.2,2.8 V0.4" fill="none" stroke="currentColor" stroke-width="1.2"/>',
    parking: '<text class="fm-icon-p" y="3.7" text-anchor="middle">P</text>',
    ball: '<circle r="4.4" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M-4.4,0 H4.4 M0,-4.4 V4.4" stroke="currentColor" stroke-width="1"/>',
    tree: '<circle cy="-1.2" r="3.8" fill="currentColor"/><rect x="-0.7" y="2" width="1.4" height="3.2" fill="currentColor"/>',
    gate: '<path d="M-4.5,4.5 V-1 A4.5,4.5 0 0 1 4.5,-1 V4.5" fill="none" stroke="currentColor" stroke-width="1.5"/>',
  };
  const hash = (n) => { const v = Math.sin(n * 12.9898 + 78.233) * 43758.5453; return v - Math.floor(v); };
  function segDist(px, py, a, b) {
    const dx = b[0] - a[0], dy = b[1] - a[1], len = dx * dx + dy * dy || 1;
    const t = clamp(((px - a[0]) * dx + (py - a[1]) * dy) / len, 0, 1);
    return Math.hypot(px - a[0] - t * dx, py - a[1] - t * dy);
  }
  function textWidth(node, fallback) {
    let w = 0;
    try { w = node.getComputedTextLength(); } catch (e) { w = 0; }
    return w > 0 ? w : fallback;
  }

  // Camera: the ground is tilted away from you and slid a little sideways, so you see the front and the right side
  // of every building. P(x, y, height) turns a point of the sketch into a point on the screen.
  const S = 0.8, K = 0.24, M = 0.85, OX = 107.5, OY = 60, FLOOR_H = 11, SLAB = 16;
  const LAND = { x: 2, y: 18, w: 656, h: 396 }, LAND_BOTTOM = LAND.y + LAND.h;
  const SUN = [0.5, 0.22];                       // shadows fall to the right and a little towards you
  // Scale-model heights: a little squat, so a tall block does not hide the whole playground behind it
  const modelHeight = (floors) => FLOOR_H * 0.64 * (1 + (floors - 1) * 0.72);
  const P = (x, y, z) => [OX + S * (x - K * y), OY + S * M * y - S * (z || 0)];
  const pts = (list) => list.map((p) => p[0].toFixed(1) + "," + p[1].toFixed(1)).join(" ");
  const poly = (list, cls, parent, extra) => el("polygon", Object.assign({ points: pts(list), class: cls }, extra || {}), parent);
  const line = (list, cls, parent) => el("polyline", { points: pts(list), class: cls }, parent);
  function roundRect(x, y, w, h, r) {     // clockwise, starting at the top-right corner
    const out = [];
    [[x + w - r, y + r, -90], [x + w - r, y + h - r, 0], [x + r, y + h - r, 90], [x + r, y + r, 180]].forEach(([cx, cy, a0]) => {
      for (let i = 0; i <= 6; i++) { const a = (a0 + i * 15) * Math.PI / 180; out.push([cx + r * Math.cos(a), cy + r * Math.sin(a)]); }
    });
    return out;
  }
  function hull(list) {
    const p = list.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    const half = (arr) => arr.reduce((h, q) => { while (h.length >= 2 && cross(h[h.length - 2], h[h.length - 1], q) <= 0) h.pop(); h.push(q); return h; }, []);
    const lower = half(p), upper = half(p.slice().reverse());
    return lower.slice(0, -1).concat(upper.slice(0, -1));
  }
  function box(x, y, w, h, z0, z1, cls, parent, extra) {
    const g = el("g", Object.assign({ class: cls }, extra || {}), parent);
    poly([P(x + w, y, z1), P(x + w, y + h, z1), P(x + w, y + h, z0), P(x + w, y, z0)], "fm-face-right", g);
    poly([P(x, y + h, z1), P(x + w, y + h, z1), P(x + w, y + h, z0), P(x, y + h, z0)], "fm-face-front", g);
    poly([P(x, y, z1), P(x + w, y, z1), P(x + w, y + h, z1), P(x, y + h, z1)], "fm-face-top", g);
    return g;
  }

  function drawCampus() {
    const N = GROUNDS.nodes, places = GROUNDS.places;
    const segs = GROUNDS.roads.map(([a, b]) => [N[a], N[b]]);
    const solid = (p) => p.kind === "building" || p.kind === "block";
    const isTarget = (p) => !!(target && target.floor === CAMPUS && target.name === p.name);
    const clickable = (g, p) => {
      const pick = () => (p.kind === "block" ? openBlock(0) : select(CAMPUS, p.name));
      g.addEventListener("click", pick);
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
      return g;
    };
    const placeGroup = (p, parent, cls) => clickable(el("g", {
      class: (cls || "fm-place") + (isTarget(p) ? " is-target" : ""), "data-kind": p.kind, tabindex: "0", role: "button",
      "aria-label": p.kind === "block" ? `${p.name}: open its floor plan` : `${p.name}, campus` }, parent), p);

    const defs = el("defs");
    const leaf = (id, a, b) => `<radialGradient id="${id}" cx="38%" cy="32%" r="70%"><stop offset="0" stop-color="${a}"/><stop offset="1" stop-color="${b}"/></radialGradient>`;
    defs.innerHTML =
      '<filter id="fm-blur" x="-80%" y="-80%" width="260%" height="260%"><feGaussianBlur stdDeviation="8"/></filter>' +
      '<filter id="fm-soft" x="-20%" y="-20%" width="140%" height="140%"><feGaussianBlur stdDeviation="1.4"/></filter>' +
      '<linearGradient id="fm-earth" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#cf8f66"/><stop offset="1" stop-color="#a9643f"/></linearGradient>' +
      '<linearGradient id="fm-ground" x1="0" y1="0" x2="0.3" y2="1"><stop offset="0" stop-color="#f4eddf"/><stop offset="1" stop-color="#ece2cd"/></linearGradient>' +
      leaf("fm-leaf-grove", "#a6cb86", "#55864a") + leaf("fm-leaf-park", "#bcd89c", "#6f9f5c") + leaf("fm-leaf-edge", "#b0cf8f", "#62925a");

    const layer = {};
    ["slab", "ground", "roads", "shadows", "route", "glow", "objects", "marks", "labels"].forEach((k) => { layer[k] = el("g", { class: "fm-l-" + k }); });

    // The slab: land on top, layered earth on the two sides you can see, a soft shadow on the table
    const top = roundRect(LAND.x, LAND.y, LAND.w, LAND.h, 26);
    const topScr = top.map(([x, y]) => P(x, y));
    const down = (q, d) => [q[0], q[1] + d];
    const [sx0, sy0] = P(LAND.x + LAND.w * 0.55, LAND_BOTTOM);
    el("ellipse", { cx: sx0 + 4, cy: sy0 + SLAB + 4, rx: 320, ry: 22, class: "fm-table-shadow", filter: "url(#fm-blur)" }, layer.slab);
    poly(topScr.map((q) => down(q, SLAB)), "fm-earth-base", layer.slab);
    const strata = [[], []];
    top.forEach((a, i) => {
      const b = top[(i + 1) % top.length], nx = b[1] - a[1], ny = -(b[0] - a[0]);
      if (nx <= 0.01 && ny <= 0.01) return;                       // faces away from you
      const A = P(a[0], a[1]), B = P(b[0], b[1]);
      poly([A, B, down(B, SLAB), down(A, SLAB)], ny >= nx ? "fm-earth-front" : "fm-earth-right", layer.slab);
      strata[0].push(`M${A[0].toFixed(1)},${(A[1] + SLAB * 0.42).toFixed(1)}L${B[0].toFixed(1)},${(B[1] + SLAB * 0.42).toFixed(1)}`);
      strata[1].push(`M${A[0].toFixed(1)},${(A[1] + SLAB * 0.74).toFixed(1)}L${B[0].toFixed(1)},${(B[1] + SLAB * 0.74).toFixed(1)}`);
    });
    strata.forEach((d) => el("path", { d: d.join(""), class: "fm-strata" }, layer.slab));
    poly(topScr, "fm-land", layer.slab);

    // ---- Ground: lawns, the playground, the car park ----
    const gardens = [];
    places.filter((p) => p.kind === "green").forEach((p) => {
      const [x, y, w, h] = p.box, g = placeGroup(p, layer.ground);
      poly(roundRect(x, y, w, h, 10).map(([a, b]) => P(a, b)), "fm-lawn", g);
      gardens.push(p);
    });
    const cars = [];
    places.filter((p) => p.kind === "open").forEach((p) => {
      const [x, y, w, h] = p.box, g = placeGroup(p, layer.ground);
      if (p.icon === "parking" || /parking/i.test(p.name)) {
        poly(roundRect(x, y, w, h, 6).map(([a, b]) => P(a, b)), "fm-lot", g);
        const tall = h >= w, depth = Math.min(19, (tall ? w : h) * 0.3);
        for (let s = (tall ? y : x) + 6, i = 0; s + 9 <= (tall ? y + h : x + w) - 4; s += 11, i++) {
          if (tall) {
            line([P(x + 3, s), P(x + 3 + depth, s)], "fm-bay", g);
            line([P(x + w - 3 - depth, s), P(x + w - 3, s)], "fm-bay", g);
            if (hash(i * 3.3 + x) > 0.38) cars.push([x + 4, s + 2, 15, 7, i]);
            if (hash(i * 5.1 + y) > 0.5) cars.push([x + w - 19, s + 2, 15, 7, i + 7]);
          } else {
            line([P(s, y + 3), P(s, y + 3 + depth)], "fm-bay", g);
            line([P(s, y + h - 3 - depth), P(s, y + h - 3)], "fm-bay", g);
            if (hash(i * 3.3 + x) > 0.38) cars.push([s + 2, y + 4, 7, 15, i]);
          }
        }
        line(tall ? [P(x + w / 2, y + 8), P(x + w / 2, y + h - 8)] : [P(x + 8, y + h / 2), P(x + w - 8, y + h / 2)], "fm-aisle", g);
      } else {
        poly(roundRect(x, y, w, h, 6).map(([a, b]) => P(a, b)), "fm-pitch", g);
        const m = 5, cx = x + w / 2, cy = y + h / 2, gw = Math.min(16, w * 0.1), gh = Math.min(h * 0.56, 30);
        const rect = (rx, ry, rw, rh) => poly([P(rx, ry), P(rx + rw, ry), P(rx + rw, ry + rh), P(rx, ry + rh)], "fm-pitch-line", g);
        rect(x + m, y + m, w - 2 * m, h - 2 * m);
        line([P(cx, y + m), P(cx, y + h - m)], "fm-pitch-line", g);
        const r = Math.min(h / 2 - m - 2, 11), ring = [];
        for (let i = 0; i <= 24; i++) { const a = i / 24 * Math.PI * 2; ring.push(P(cx + r * Math.cos(a), cy + r * Math.sin(a))); }
        line(ring, "fm-pitch-line", g);
        rect(x + m, cy - gh / 2, gw, gh);
        rect(x + w - m - gw, cy - gh / 2, gw, gh);
      }
    });

    // ---- Roads (kerb, surface, faint centre line), carried out through each gate ----
    const gates = places.filter((p) => p.kind === "gate");
    const roadPts = [...segs, ...gates.map((p) => [N[p.door], [N[p.door][0], LAND_BOTTOM]])];
    const d = roadPts.map(([a, b]) => { const A = P(a[0], a[1]), B = P(b[0], b[1]); return `M${A[0].toFixed(1)},${A[1].toFixed(1)}L${B[0].toFixed(1)},${B[1].toFixed(1)}`; }).join("");
    ["fm-road-kerb", "fm-road", "fm-road-line"].forEach((cls) => el("path", { d, class: cls }, layer.roads));

    // ---- Things standing on the ground, drawn back to front ----
    const objects = [];
    const solids = places.filter((p) => p.kind !== "green");
    const freeOf = (tx, ty, r, own) => {
      if (tx - r < LAND.x + 8 || tx + r > LAND.x + LAND.w - 8 || ty - r < LAND.y + 6 || ty + r > LAND_BOTTOM - 6) return false;
      if (own) { const [x, y, w, h] = own.box; if (tx - r < x + 3 || tx + r > x + w - 3 || ty - r < y + 3 || ty + r > y + h - 3) return false; }
      const list = own ? solids : places;
      if (list.some((q) => { const [qx, qy, qw, qh] = q.box; return tx > qx - r - 4 && tx < qx + qw + r + 4 && ty > qy - r - 4 && ty < qy + qh + r + 4; })) return false;
      return !segs.some(([a, b]) => segDist(tx, ty, a, b) < 9 + r);
    };
    function addTree(tx, ty, r, tone) {
      const trunk = r * 0.95;
      const [shx, shy] = P(tx + SUN[0] * (trunk + r), ty + SUN[1] * (trunk + r));
      el("ellipse", { cx: shx, cy: shy, rx: r * S * 1.08, ry: r * S * 0.62, class: "fm-tree-shadow" }, layer.shadows);
      objects.push({ key: ty, draw: () => {
        const g = el("g", { class: "fm-tree" }, layer.objects);
        line([P(tx, ty, 0), P(tx, ty, trunk + 1)], "fm-trunk", g);
        const [cx, cy] = P(tx, ty, trunk + r * 0.85);
        el("circle", { cx, cy, r: r * S, fill: `url(#fm-leaf-${tone})`, class: "fm-canopy" }, g);
      } });
    }
    gardens.forEach((p) => {
      const [x, y, w, h] = p.box;
      if (/grove|orchard/i.test(p.name)) {
        for (let row = 0, ty = y + 12; ty < y + h - 6; row++, ty += 17) {
          for (let tx = x + 12 + (row % 2 ? 9.5 : 0); tx < x + w - 6; tx += 19) {
            const r = 6 + hash(tx * 7 + ty) * 1.2;
            if (freeOf(tx, ty, r, p)) addTree(tx, ty, r, "grove");
          }
        }
      } else {
        for (let gy = y + 13; gy < y + h - 6; gy += 19) {
          for (let gx = x + 13; gx < x + w - 6; gx += 21) {
            const k = gx * 3.1 + gy * 7.7;
            if (hash(k) < 0.42) continue;
            const tx = gx + (hash(k + 1) - 0.5) * 12, ty = gy + (hash(k + 2) - 0.5) * 10, r = 5.5 + hash(k + 3) * 3.8;
            if (freeOf(tx, ty, r, p)) addTree(tx, ty, r, "park");
          }
        }
      }
    });
    for (let gy = LAND.y + 14; gy < LAND_BOTTOM - 10; gy += 22) {        // trees on the rest of the campus land
      for (let gx = LAND.x + 14; gx < LAND.x + LAND.w - 10; gx += 22) {
        const k = gx * 1.7 + gy * 9.3, edge = gx < 40 || gx > 620 || gy < 40;
        if (hash(k) < (edge ? 0.35 : 0.7)) continue;
        const tx = gx + (hash(k + 4) - 0.5) * 8, ty = gy + (hash(k + 5) - 0.5) * 8, r = 5 + hash(k + 6) * 3;
        if (freeOf(tx, ty, r, null)) addTree(tx, ty, r, "edge");
      }
    }
    const CAR_COLOURS = ["#c96442", "#2f5d73", "#f4ead8", "#3a3029", "#8fa3c4", "#b7791f"];
    cars.forEach(([x, y, w, h, i]) => {
      const [a, b] = P(x + w / 2 + SUN[0] * 5, y + h / 2 + SUN[1] * 5);
      el("ellipse", { cx: a, cy: b, rx: w * S * 0.55, ry: h * S * 0.55, class: "fm-tree-shadow" }, layer.shadows);
      objects.push({ key: y + h, draw: () => {
        const g = el("g", { class: "fm-car", style: `--car:${CAR_COLOURS[Math.floor(hash(i * 2.7 + x) * CAR_COLOURS.length)]}` }, layer.objects);
        box(x, y, w, h, 0, 3.6, "fm-car-body", g);
        const cabin = w > h ? [x + 4, y + 1, w - 8, h - 2] : [x + 1, y + 4, w - 2, h - 8];
        box(cabin[0], cabin[1], cabin[2], cabin[3], 3.6, 6.4, "fm-car-cabin", g);
      } });
    });

    const pills = [];
    const liveFor = {};
    places.filter(solid).forEach((p) => {
      const [x, y, w, h] = p.box, floors = p.floors || (p.kind === "block" ? 4 : 2), H = modelHeight(floors), storey = H / floors;
      const foot = [[x, y], [x + w, y], [x + w, y + h], [x, y + h]];
      poly(hull([...foot, ...foot.map(([a, b]) => [a + SUN[0] * H, b + SUN[1] * H])].map(([a, b]) => P(a, b))), "fm-shadow", layer.shadows, { filter: "url(#fm-soft)" });
      const live = liveState(p.zone);
      if (live) {
        liveFor[p.name] = live;
        const [gx, gy] = P(x + w / 2, y + h / 2);
        liveNodes.push({ els: [el("ellipse", { cx: gx, cy: gy, rx: w * S / 2 + 18, ry: h * S * M / 2 + 14, class: "fm-live-glow",
                                               filter: "url(#fm-blur)", "data-level": live.level }, layer.glow)], zone: p.zone });
      }
      // A big block in the middle (the Main block) hides what is behind it, so its sign stands in front of it
      pills.push({ p, anchor: P(x + w / 2, y + h / 2, H), lift: true, below: p.kind === "block" ? P(x + w * 0.3, y + h) : null });
      objects.push({ key: y + h, draw: () => {
        const g = placeGroup(p, layer.objects, "fm-place fm-obj");
        box(x, y, w, h, 0, H, "fm-bldg", g);
        const dn = N[p.door], front = dn && Math.abs(dn[1] - (y + h)) < 2, right = dn && !front && Math.abs(dn[0] - (x + w)) < 2;
        const doorX = front ? clamp(dn[0], x + 7, x + w - 7) : null;
        for (let f = 0; f < floors; f++) {                       // windows, a row per floor
          const za = f * storey + storey * 0.3, zb = za + storey * 0.46;
          for (let wx = x + 5; wx + 4 <= x + w - 4; wx += 8.5) {
            if (f === 0 && doorX !== null && Math.abs(wx + 2 - doorX) < 9) continue;
            poly([P(wx, y + h, zb), P(wx + 4, y + h, zb), P(wx + 4, y + h, za), P(wx, y + h, za)], "fm-window", g);
          }
        }
        if (front) {
          poly([P(doorX - 4, y + h, 7.5), P(doorX + 4, y + h, 7.5), P(doorX + 4, y + h, 0), P(doorX - 4, y + h, 0)], "fm-door", g);
          box(doorX - 7, y + h, 14, 3.5, 7.5, 9, "fm-canopy", g);
        } else if (right) {
          const dy = clamp(dn[1], y + 5, y + h - 5);
          poly([P(x + w, dy - 4, 7.5), P(x + w, dy + 4, 7.5), P(x + w, dy + 4, 0), P(x + w, dy - 4, 0)], "fm-door", g);
        }
        poly([P(x + 2.5, y + 2.5, H), P(x + w - 2.5, y + 2.5, H), P(x + w - 2.5, y + h - 2.5, H), P(x + 2.5, y + h - 2.5, H)], "fm-parapet", g);
        if (p.kind === "block") {          // the Main block is a ring of rooms round a courtyard: look down into it
          const cw = w * 0.46, ch = h * 0.5, c0 = x + (w - cw) / 2, c1 = y + (h - ch) / 2 - h * 0.04;
          const hole = [P(c0, c1, H), P(c0 + cw, c1, H), P(c0 + cw, c1 + ch, H), P(c0, c1 + ch, H)];
          const clipId = "fm-court-" + p.id;
          const cp = el("clipPath", { id: clipId }, defs);
          poly(hole, "", cp);
          poly(hole, "fm-court-dark", g);
          const cg = el("g", { "clip-path": `url(#${clipId})` }, g);
          poly([P(c0, c1), P(c0 + cw, c1), P(c0 + cw, c1 + ch), P(c0, c1 + ch)], "fm-court-floor", cg);
          poly([P(c0, c1, H), P(c0 + cw, c1, H), P(c0 + cw, c1, 0), P(c0, c1, 0)], "fm-court-wall", cg);
          poly([P(c0, c1, H), P(c0, c1 + ch, H), P(c0, c1 + ch, 0), P(c0, c1, 0)], "fm-court-wall-side", cg);
          poly(hole, "fm-court-rim", g);
        } else if (w > 50) {
          box(x + w * 0.7, y + h * 0.18, 10, Math.min(8, h * 0.28), H, H + 4, "fm-roof-unit", g);
          if (w > 90) box(x + w * 0.16, y + h * 0.2, 8, Math.min(7, h * 0.26), H, H + 3, "fm-roof-unit", g);
        }
      } });
    });

    // Gates: two pillars and an arch where the road leaves the campus; the name is cut into the slab below
    gates.forEach((p) => {
      const gx = N[p.door][0], gy = LAND_BOTTOM - 3;
      objects.push({ key: LAND_BOTTOM, draw: () => {
        const g = placeGroup(p, layer.objects, "fm-place fm-gate");
        poly([P(gx - 24, gy - 18), P(gx + 24, gy - 18), P(gx + 24, gy + 3), P(gx - 24, gy + 3)], "fm-hit", g);
        box(gx - 17, gy - 4, 5, 5, 0, 16, "fm-pillar", g);
        box(gx + 12, gy - 4, 5, 5, 0, 16, "fm-pillar", g);
        const A = P(gx - 14.5, gy - 1.5, 16), B = P(gx + 14.5, gy - 1.5, 16), C = P(gx, gy - 1.5, 27);
        el("path", { d: `M${A[0]},${A[1]} Q${C[0]},${C[1]} ${B[0]},${B[1]}`, class: "fm-gate-arch" }, g);
        const [tx, ty] = P(gx, LAND_BOTTOM);
        el("text", { x: tx, y: ty + SLAB * 0.66 + 2.4, "text-anchor": "middle", class: "fm-engrave" }, g).textContent = p.name.toUpperCase();
      } });
    });

    objects.sort((a, b) => a.key - b.key).forEach((o) => o.draw());

    // Compass, pointing along the sketch's "up"
    const [nx, ny] = [S * K, -S * M], ang = Math.atan2(nx, -ny) * 180 / Math.PI;
    const c = el("g", { class: "fm-compass", transform: "translate(626 30)", "aria-hidden": "true" });
    el("circle", { r: 14 }, c);
    const needle = el("g", { transform: `rotate(${ang.toFixed(1)})` }, c);
    el("path", { d: "M0,-10 L3.4,0 L-3.4,0 Z", class: "fm-needle-n" }, needle);
    el("path", { d: "M0,10 L3.4,0 L-3.4,0 Z", class: "fm-needle-s" }, needle);
    el("text", { x: 0, y: 3.2, "text-anchor": "middle", class: "fm-compass-n", transform: `rotate(${ang.toFixed(1)}) translate(0 -17) rotate(${(-ang).toFixed(1)})` }, c).textContent = "N";

    // Route from the Main Gate along the roads (buildings in front of it hide it, as they would)
    if (target && target.floor === CAMPUS) {
      const p = places.find((q) => q.name === target.name);
      const path = p && roadPath(GROUNDS.start, p.door);
      if (path && path.length > 1) {
        const scr = path.map(([a, b]) => P(a, b));
        line(scr, "fm-route-casing", layer.route);
        line(scr, "fm-route fm-route-campus" + (reduceMotion ? "" : " is-moving"), layer.route);
        const [ax, ay] = scr[0], [bx, by] = scr[scr.length - 1];
        el("ellipse", { cx: ax, cy: ay, rx: 11, ry: 8, class: "fm-you-ring" + (reduceMotion ? "" : " is-moving") }, layer.marks);
        el("ellipse", { cx: ax, cy: ay, rx: 5.5, ry: 4.4, class: "fm-you" }, layer.marks);
        el("ellipse", { cx: bx, cy: by, rx: 8.5, ry: 6.4, class: "fm-goal-ring" }, layer.marks);
        el("ellipse", { cx: bx, cy: by, rx: 4.2, ry: 3.3, class: "fm-goal" }, layer.marks);
      }
    }

    // ---- Name signs: dark pills floating over the buildings, light tags on gardens and grounds ----
    places.filter((p) => (p.kind === "green" || p.kind === "open")).forEach((p) => {
      const [x, y, w, h] = p.box;
      pills.push({ p, anchor: P(x + w / 2, y + h * 0.32), lift: false });     // the back part stays visible behind taller things
    });
    const taken = [];
    const free = (r) => !taken.some((t) => r.x < t.x + t.w + 3 && r.x + r.w + 3 > t.x && r.y < t.y + t.h + 3 && r.y + r.h + 3 > t.y);
    // Live places first (they must always show), then the Main block, then the rest
    const rank = (q) => (q.p.zone ? 0 : q.p.kind === "block" ? 1 : q.lift ? 2 : 3);
    pills.sort((a, b) => rank(a) - rank(b)).forEach(({ p, anchor, lift, below }) => {
      const ground = !lift && !p.icon;
      const live = liveFor[p.name];
      const g = clickable(el("g", { class: "fm-pill" + (ground ? " fm-pill-ground" : "") + (isTarget(p) ? " is-target" : ""), "aria-hidden": "true",
                                    "data-kind": p.kind }, layer.labels), p);
      const stem = lift ? el("line", { class: "fm-pill-stem" }, g) : null;
      const bg = el("rect", {}, g);
      const name = el("text", { class: ground ? "fm-pill-ground-name" : "fm-pill-name" }, g);
      name.textContent = ground ? p.name.toUpperCase() : p.name;
      const nameW = textWidth(name, p.name.length * (ground ? 6.6 : 6.1));
      const iconKey = p.icon || (p.kind === "green" ? "tree" : p.kind === "open" ? "ball" : null);
      const icon = ICONS[iconKey] ? (ground ? 14 : 19) : 0;
      let chip = null, chipW = 0;
      if (p.kind === "block") {
        chip = el("text", { class: "fm-pill-chip-text", "text-anchor": "middle" }, g);
        chip.textContent = "FLOORS ›";
        chipW = textWidth(chip, 42) + 12;
      }
      let status = null, statusW = 0;
      if (live) {
        g.setAttribute("data-level", live.level);
        status = el("text", { class: "fm-pill-status", "text-anchor": "middle" }, g);
        status.textContent = "● " + live.short;
        statusW = Math.max(textWidth(status, 70), 76);        // room for "● CROWDED 100%" so it never jumps
      }
      const line1W = icon + nameW + (chip ? chipW + 6 : 0);
      const W = Math.max(line1W, statusW) + (ground ? 12 : 16), H = status ? 34 : ground ? 17 : 22;
      let rect = null;
      const tries = [];
      if (below) [8, 14, 20].forEach((dy) => [0, -24, 24].forEach((dx) => tries.push({ x: below[0] - W / 2 + dx, y: below[1] + dy, foot: below })));
      (lift ? [0, -10, -20, -30, -40] : [0, 12, -12, 24, -24, 36]).forEach((dy) => [0, -24, 24, -48, 48].forEach((dx) =>
        tries.push({ x: anchor[0] - W / 2 + dx, y: anchor[1] - (lift ? 14 + H : H / 2) + dy, foot: anchor })));
      let foot = anchor;
      for (const tr of tries) {
        const r = { x: clamp(tr.x, 4, 656 - W), y: tr.y, w: W, h: H };
        if (free(r)) { rect = r; foot = tr.foot; break; }
      }
      if (!rect) { g.remove(); return; }                   // no room: leave it off rather than cover another sign
      taken.push(rect);
      const { x: left, y: topY } = rect, mid = status ? topY + 12 : topY + H / 2;
      if (stem) {
        const under = foot[1] < topY;                       // sign hangs below its building
        Object.entries({ x1: foot[0], y1: foot[1], x2: clamp(foot[0], left + 10, left + W - 10), y2: under ? topY : topY + H }).forEach(([k, v]) => stem.setAttribute(k, v));
        el("ellipse", { cx: foot[0], cy: foot[1], rx: 2.2, ry: 1.6, class: "fm-pill-foot" }, g);
      }
      Object.entries({ x: left, y: topY, width: W, height: H, rx: H / 2 > 11 ? 10 : H / 2, class: "fm-pill-bg" }).forEach(([k, v]) => bg.setAttribute(k, v));
      let at = left + (W - line1W) / 2;
      if (icon) {
        const ir = ground ? 5.5 : 7.5;
        el("circle", { cx: at + ir, cy: mid, r: ir, class: "fm-pill-icon-bg" }, g);
        el("g", { class: "fm-pill-icon", transform: `translate(${at + ir} ${mid}) scale(${ground ? 0.7 : 0.92})` }, g).innerHTML = ICONS[iconKey];
        at += icon;
      }
      name.setAttribute("x", at);
      name.setAttribute("y", mid + (ground ? 3 : 3.6));
      at += nameW;
      if (chip) {
        el("rect", { x: at + 6, y: mid - 7.5, width: chipW, height: 15, rx: 7.5, class: "fm-pill-chip" }, g);
        chip.setAttribute("x", at + 6 + chipW / 2);
        chip.setAttribute("y", mid + 3);
        g.appendChild(chip);
      }
      if (status) {
        status.setAttribute("x", left + W / 2);
        status.setAttribute("y", topY + 27.5);
        liveNodes.push({ els: [g], label: status, zone: p.zone });
      }
    });
  }

  function draw() {
    svg.innerHTML = "";
    liveNodes = [];
    const campus = floorIndex === CAMPUS;
    if (!campus) {                    // graph paper only for the floor plans; the campus has its own ground
      const grid = el("g", { class: "fm-grid" });
      for (let x = 20; x < 660; x += 24) el("line", { x1: x, y1: 0, x2: x, y2: 440 }, grid);
      for (let y = 8; y < 440; y += 24) el("line", { x1: 0, y1: y, x2: 660, y2: y }, grid);
    }
    if (section) section.dataset.view = campus ? "campus" : "block";
    if (views) views.querySelectorAll("button").forEach((b) => {
      const on = (b.dataset.view === "campus") === campus;
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
    lift.querySelectorAll("button").forEach((b, i) => {
      b.classList.toggle("is-on", i === floorIndex);
      b.setAttribute("aria-pressed", i === floorIndex ? "true" : "false");
    });
    svg.setAttribute("aria-label", campus ? "Campus map" : `Floor map of the ${MAP.building}, ${MAP.floors[floorIndex].name}`);
    if (campus) { drawCampus(); return; }

    const floor = MAP.floors[floorIndex];
    el("rect", { x: X0 + T, y: Y0 + T, width: X1 - X0 - 2 * T, height: Y1 - Y0 - 2 * T, class: "fm-court" });
    el("text", { x: (X0 + X1) / 2, y: (Y0 + Y1) / 2 + 4, class: "fm-court-label", "text-anchor": "middle" }).textContent = "COURTYARD";

    // Stairs on this floor
    (MAP.stairs || []).forEach((s) => {
      if (!s.floors.includes(floor.id)) return;
      const spot = stairSpot(s), g = el("g", { class: "fm-stairs", "data-id": s.id });
      if (s.side === "front") {
        const [x, y] = [spot.at[0], Y1 - T];
        el("path", { d: `M${x - 30},${y} A30,30 0 0 1 ${x + 30},${y}`, class: "fm-stairs-shape" }, g);
        for (let i = 1; i < 5; i++) el("line", { x1: x - 30 + i * 3, y1: y - i * 6, x2: x + 30 - i * 3, y2: y - i * 6, class: "fm-step" }, g);
      } else {
        const x = s.side === "left" ? X0 - 36 : X1 + 2, y = spot.at[1] - 25;
        el("rect", { x, y, width: 34, height: 50, rx: 3, class: "fm-stairs-shape" }, g);
        for (let i = 1; i < 7; i++) el("line", { x1: x, y1: y + i * 7.1, x2: x + 34, y2: y + i * 7.1, class: "fm-step" }, g);
        el("text", { x: x + 17, y: y + 64, "text-anchor": "middle", class: "fm-small" }, g).textContent = "Stairs";
      }
    });

    // Rooms
    const rooms = layout(floor);
    rooms.forEach((r) => {
      const hit = target && target.floor === floorIndex && target.name === r.name;
      const g = el("g", { class: "fm-room" + (hit ? " is-target" : ""), "data-type": r.type, tabindex: "0", role: "button",
                          "aria-label": `${r.name}, ${floor.name}` });
      el("rect", { x: r.x + 1, y: r.y + 1, width: r.w - 2, height: r.h - 2, rx: 3 }, g);
      const tight = r.w < 60 && r.name.split(" ").some((word) => word.length * 6.6 > r.w - 8);   // long word, thin box
      const lines = wrap(r.name, r.w, tight ? 5.4 : 6.6);
      lines.forEach((line, i) => {
        el("text", { x: r.x + r.w / 2, y: r.y + r.h / 2 + 4 + (i - (lines.length - 1) / 2) * (tight ? 11 : 13), "text-anchor": "middle",
                     class: (/\d/.test(line) ? "fm-num" : "fm-name") + (tight ? " fm-tight" : "") }, g).textContent = line;
      });
      const pick = () => select(floorIndex, r.name);
      g.addEventListener("click", pick);
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
    });
    el("rect", { x: X0, y: Y0, width: X1 - X0, height: Y1 - Y0, class: "fm-wall" });
    el("rect", { x: X0 + T, y: Y0 + T, width: X1 - X0 - 2 * T, height: Y1 - Y0 - 2 * T, class: "fm-wall fm-wall-inner" });

    if (floorIndex === 0) {
      const e = entrance(floor).at;
      el("path", { d: `M${e[0] - 12},${e[1] + 8} L${e[0]},${e[1] - 4} L${e[0] + 12},${e[1] + 8}`, class: "fm-arrow" });
      el("text", { x: e[0], y: e[1] + 26, "text-anchor": "middle", class: "fm-small fm-caps" }).textContent = "MAIN ENTRANCE";
    }

    // Route to the chosen room
    if (target && target.floor === floorIndex) {
      const goals = rooms.filter((r) => r.name === target.name);
      let start, startCorr;
      if (floorIndex === 0) { const e = entrance(floor); start = e.at; startCorr = e.corr; }
      else {
        // Same stairs Bella names (worked out in floor_map.py); our own guess only if the file has none
        const s = (MAP.stairs || []).find((x) => x.id === goals[0].via) || bestStairs(MAP.floors[0], floor, door(goals[0]));
        if (s) { const spot = stairSpot(s); start = spot.at; startCorr = spot.corr; target.stairs = s; }
      }
      if (start) {
        const goal = goals.map((r) => ({ r, w: walk(startCorr, door(r)) })).sort((a, b) => a.w.length - b.w.length)[0];
        const pts = [start, ...goal.w.points];
        const route = el("polyline", { points: pts.map((p) => p.map((v) => v.toFixed(1)).join(",")).join(" "),
                                       class: "fm-route" + (reduceMotion ? "" : " is-moving") });
        route.setAttribute("aria-hidden", "true");
        el("circle", { cx: start[0], cy: start[1], r: 5.5, class: "fm-you" });
        const end = door(goal.r);
        el("circle", { cx: end[0], cy: end[1], r: 6, class: "fm-goal" });
      }
    }
  }

  // ---------- picking a room or a place ----------
  function clearTarget(heading, note) {
    target = null;
    draw();
    title.textContent = heading;
    sub.textContent = note;
    steps.innerHTML = "";
  }
  function resetSearch() {          // switching map or floor by hand: an old search would no longer match what is shown
    input.value = "";
    results.innerHTML = "";
  }
  function openBlock(index) {
    resetSearch();
    floorIndex = index;
    clearTarget(`${MAP.building} · ${MAP.floors[index].name}`, "Tap a room, change floor with the lift buttons, or search a room number.");
  }
  function openCampus() {
    resetSearch();
    floorIndex = CAMPUS;
    clearTarget("Campus", "Tap a building or search one. The dotted route starts at the Main Gate." +
                (GROUNDS.places.some((p) => liveState(p.zone)) ? " Buildings with a live camera show how busy they are." : ""));
  }

  function fillSteps(list) {
    steps.innerHTML = "";
    list.forEach((text, i) => {
      const li = document.createElement("li");
      const n = document.createElement("span");
      n.className = "fm-step-no";
      n.textContent = String(i + 1).padStart(2, "0");
      li.append(n, document.createTextNode(text));
      steps.appendChild(li);
    });
  }
  function scrollToX(x, jump) {     // phones: bring the room / building into view inside the sideways scroller
    if (scroller && scroller.scrollWidth > scroller.clientWidth) {
      scroller.scrollTo({ left: (x / 660) * scroller.scrollWidth - scroller.clientWidth / 2, behavior: reduceMotion || jump ? "auto" : "smooth" });
    }
  }

  function select(index, name, jump) {
    floorIndex = index;
    target = { floor: index, name };
    draw();
    if (index === CAMPUS) {
      const p = GROUNDS.places.find((q) => q.name === name);
      const live = liveState(p.zone);
      title.textContent = `${name} · Campus`;
      sub.textContent = (p.where ? p.where.charAt(0).toUpperCase() + p.where.slice(1) + "." : "") + (live ? ` Live now: ${live.long}.` : "");
      fillSteps(p.door === GROUNDS.start ? ["All the walking routes on this map start here"]
        : ["Come in by the Main Gate", `Follow the dotted road to the ${name}`]);
      scrollToX(p.box[0] + p.box[2] / 2, jump);
      return;
    }
    const floor = MAP.floors[index];
    const room = layout(floor).find((r) => r.name === name);
    title.textContent = `${name} · ${floor.name}`;
    sub.textContent = `${MAP.building}, ${SIDE_TEXT[room.side]}.`;
    const list = GROUNDS ? [`Come in by the Main Gate and walk up the road to the ${MAP.building}`, MAP.entrance] : [MAP.entrance];
    if (index > 0 && target.stairs) list.push(`Take the ${target.stairs.name} up to the ${floor.name}`);
    list.push(`Follow the dotted line to ${name}`);
    fillSteps(list);
    scrollToX(room.x + room.w / 2, jump);
  }

  const squash = (s) => (s || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
  const FILLER = /\b(where|is|the|room|no|number|find|show|me|of|a|an|please|located|location)\b/gi;
  // 3 = exactly its own name ("lab 208"); 2.5 = exactly a nickname; 2 = a good match; 1 = loose match.
  // Names with numbers never match loosely, so "lab 208" does not also find "Lab 2".
  function score(q, name, also) {
    let best = 0;
    [name, ...(also || [])].map(squash).forEach((n, i) => {
      const s = n === q ? (i === 0 ? 3 : 2.5) : n.includes(q) ? 2 : (q.length > 3 && !/\d/.test(n) && q.includes(n) ? 1 : 0);
      best = Math.max(best, s);
    });
    return best;
  }
  function search(query) {
    const q = squash(query.replace(FILLER, " "));
    if (q.length < 2) return [];
    const found = new Map();
    MAP.floors.forEach((floor, index) => {
      ["back", "front", "left", "right"].forEach((side) => (floor[side] || []).forEach((r) => {
        const s = score(q, r.name, r.also), key = index + "|" + r.name;
        if (s && (!found.has(key) || found.get(key).score < s)) found.set(key, { floor: index, name: r.name, score: s });
      }));
    });
    (GROUNDS ? GROUNDS.places : []).forEach((p) => {
      const s = score(q, p.name, p.also);
      if (s) found.set("campus|" + p.name, { floor: CAMPUS, name: p.name, score: s });
    });
    // Same match: campus first, then the lower floor
    return [...found.values()].sort((a, b) => b.score - a.score || a.floor - b.floor).slice(0, 8);
  }

  function showResults(query, jump) {
    results.innerHTML = "";
    if (!query.trim()) return;
    const hits = search(query);
    if (!hits.length) {
      const p = document.createElement("p");
      p.className = "fm-none";
      p.textContent = `Nothing called "${query.trim()}" on the map yet. Try a room number like 208, or ask Bella.`;
      results.appendChild(p);
      clearTarget("Not on the map yet", GROUNDS ? "The map shows the campus buildings and the rooms of the main block. Ask Bella about anything else."
                                                 : "This map shows the rooms of the main block. Ask Bella about other buildings.");
      return;
    }
    hits.forEach((h, i) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "fm-chip" + (i === 0 ? " is-picked" : "");
      b.textContent = `${h.name} · ${h.floor === CAMPUS ? "Campus" : MAP.floors[h.floor].name}`;
      b.addEventListener("click", () => {
        results.querySelectorAll(".fm-chip").forEach((c) => c.classList.toggle("is-picked", c === b));
        select(h.floor, h.name);
      });
      results.appendChild(b);
    });
    select(hits[0].floor, hits[0].name, jump);
  }

  // ---------- controls ----------
  MAP.floors.forEach((floor, i) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = floor.id;
    b.title = floor.name;
    b.setAttribute("aria-label", floor.name);
    b.addEventListener("click", () => (GROUNDS ? openBlock(i) : (floorIndex = i, draw())));
    lift.appendChild(b);
  });
  if (views) {
    if (!GROUNDS) views.hidden = true;
    views.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
      if (b.dataset.view === "campus") openCampus();
      else openBlock(floorIndex === CAMPUS ? 0 : floorIndex);
    }));
  }
  let timer = null;
  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => showResults(input.value), 180); });
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); clearTimeout(timer); showResults(input.value); } });
  if (GROUNDS && GROUNDS.places.some((p) => p.zone)) setInterval(syncLive, 1500);

  window.FloorMap = {
    show(name, jump) {
      const hits = search(name);
      if (!hits.length) return false;
      input.value = hits[0].name;
      showResults(hits[0].name, jump);
      return true;
    },
  };

  if (GROUNDS) openCampus(); else draw();
  // Labels are sized to their text: draw again once the web fonts have loaded
  if (GROUNDS && document.fonts && document.fonts.ready) document.fonts.ready.then(() => { if (floorIndex === CAMPUS) draw(); });
  const fromLink = decodeURIComponent((location.hash.match(/^#room=(.+)$/) || [])[1] || "");
  // A link like /#room=Lab%20208 or /#room=Canteen opens the map at that room or building
  if (fromLink && window.FloorMap.show(fromLink, true)) {
    window.addEventListener("load", () => setTimeout(() => {      // after the browser restores the old scroll spot
      const bar = document.querySelector(".topbar");                 // keep the search box clear of the sticky top bar
      const y = section.getBoundingClientRect().top + window.scrollY - (bar ? bar.offsetHeight : 70) - 12;
      window.scrollTo({ top: y });
    }, 200));
  }
})();
