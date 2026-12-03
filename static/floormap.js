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

  // ---------- campus grounds: drawn like a printed site plan (paper land, white roads, raised buildings, dark labels) ----------
  // Icons are tiny 12 x 12 drawings centred on 0,0, filled with the label's text colour.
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
  const LAND_TOP = 18, LAND_BOTTOM = 414;

  function drawCampus() {
    const N = GROUNDS.nodes, places = GROUNDS.places;
    const segs = GROUNDS.roads.map(([a, b]) => [N[a], N[b]]);
    const solidKinds = new Set(["building", "block"]);
    const isTarget = (p) => !!(target && target.floor === CAMPUS && target.name === p.name);
    const pickOf = (p) => () => (p.kind === "block" ? openBlock(0) : select(CAMPUS, p.name));
    const clickable = (g, p) => {
      const pick = pickOf(p);
      g.addEventListener("click", pick);
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
      return g;
    };
    const placeGroup = (p, parent) => clickable(el("g", {
      class: "fm-place" + (isTarget(p) ? " is-target" : ""), "data-kind": p.kind, tabindex: "0", role: "button",
      "aria-label": p.kind === "block" ? `${p.name}: open its floor plan` : `${p.name}, campus` }, parent), p);

    const defs = el("defs");
    defs.innerHTML =
      '<filter id="fm-soft" x="-30%" y="-30%" width="160%" height="170%"><feGaussianBlur stdDeviation="3"/></filter>' +
      '<filter id="fm-blur" x="-80%" y="-80%" width="260%" height="260%"><feGaussianBlur stdDeviation="8"/></filter>' +
      '<pattern id="fm-stripes" width="14" height="14" patternUnits="userSpaceOnUse"><rect width="7" height="14" fill="rgba(255,255,255,0.13)"/></pattern>';

    // Land inside the campus wall, the world outside it
    el("rect", { x: 0, y: 0, width: 660, height: 440, class: "fm-outside" });
    el("rect", { x: 1.5, y: LAND_TOP, width: 657, height: LAND_BOTTOM - LAND_TOP, rx: 18, class: "fm-land" });

    const layers = {};
    ["ground", "roads", "shadows", "glow", "buildings", "route", "labels", "pins"].forEach((k) => { layers[k] = el("g", { class: "fm-layer-" + k }); });

    // Area names are written on the ground; keep trees off them
    const areaLabels = [];
    places.filter((p) => (p.kind === "green" || p.kind === "open") && !p.icon).forEach((p) => {
      const [x, y, w, h] = p.box, text = p.name.toUpperCase();
      areaLabels.push({ p, cx: x + w / 2, cy: y + h / 2, half: text.length * 3.9 + 8 });
    });
    const solids = places.filter((p) => p.kind !== "green");
    function blocked(tx, ty, r, own) {
      const [x, y, w, h] = own.box;
      if (tx - r < x + 3 || tx + r > x + w - 3 || ty - r < y + 3 || ty + r > y + h - 3) return true;
      if (solids.some((q) => { const [qx, qy, qw, qh] = q.box; return tx > qx - r - 3 && tx < qx + qw + r + 3 && ty > qy - r - 3 && ty < qy + qh + r + 3; })) return true;
      if (segs.some(([a, b]) => segDist(tx, ty, a, b) < 9 + r)) return true;
      return areaLabels.some((l) => l.p === own && Math.abs(tx - l.cx) < l.half + r && Math.abs(ty - l.cy) < 9 + r);
    }
    function trees(list, g) {
      list.sort((a, b) => a[1] - b[1]).forEach(([tx, ty, r]) => {
        el("circle", { cx: tx + 1.6, cy: ty + 2.4, r, class: "fm-tree-shadow" }, g);
        el("circle", { cx: tx, cy: ty, r, class: "fm-tree" }, g);
        el("circle", { cx: tx - r * 0.32, cy: ty - r * 0.36, r: r * 0.42, class: "fm-tree-hi" }, g);
      });
    }

    // Gardens: lawn stripes; a grove is planted in rows like a real orchard, a park is scattered
    places.filter((p) => p.kind === "green").forEach((p) => {
      const [x, y, w, h] = p.box, g = placeGroup(p, layers.ground), list = [];
      el("rect", { x, y, width: w, height: h, rx: 12, class: "fm-lawn" }, g);
      el("rect", { x, y, width: w, height: h, rx: 12, fill: "url(#fm-stripes)", class: "fm-lawn-stripes" }, g);
      if (/grove|orchard/i.test(p.name)) {
        for (let row = 0, ty = y + 12; ty < y + h - 6; row++, ty += 17) {
          for (let tx = x + 12 + (row % 2 ? 9.5 : 0); tx < x + w - 6; tx += 19) {
            const r = 5.6 + hash(tx * 7 + ty) * 1.1;
            if (!blocked(tx, ty, r, p)) list.push([tx, ty, r]);
          }
        }
      } else {
        for (let gy = y + 13; gy < y + h - 6; gy += 19) {
          for (let gx = x + 13; gx < x + w - 6; gx += 21) {
            const k = gx * 3.1 + gy * 7.7;
            if (hash(k) < 0.45) continue;
            const tx = gx + (hash(k + 1) - 0.5) * 12, ty = gy + (hash(k + 2) - 0.5) * 10, r = 5 + hash(k + 3) * 3.6;
            if (!blocked(tx, ty, r, p)) list.push([tx, ty, r]);
          }
        }
      }
      trees(list, g);
    });

    // Open ground: a parking lot with marked bays, or a sports field with white lines
    places.filter((p) => p.kind === "open").forEach((p) => {
      const [x, y, w, h] = p.box, g = placeGroup(p, layers.ground);
      if (p.icon === "parking" || /parking/i.test(p.name)) {
        el("rect", { x, y, width: w, height: h, rx: 7, class: "fm-lot" }, g);
        const tall = h >= w, bay = 11, depth = Math.min(20, (tall ? w : h) * 0.3);
        for (let s = (tall ? y : x) + 8; s <= (tall ? y + h : x + w) - 8; s += bay) {
          if (tall) {
            el("line", { x1: x + 3, y1: s, x2: x + 3 + depth, y2: s, class: "fm-bay" }, g);
            el("line", { x1: x + w - 3 - depth, y1: s, x2: x + w - 3, y2: s, class: "fm-bay" }, g);
          } else {
            el("line", { x1: s, y1: y + 3, x2: s, y2: y + 3 + depth, class: "fm-bay" }, g);
            el("line", { x1: s, y1: y + h - 3 - depth, x2: s, y2: y + h - 3, class: "fm-bay" }, g);
          }
        }
        if (tall) el("line", { x1: x + w / 2, y1: y + 8, x2: x + w / 2, y2: y + h - 8, class: "fm-aisle" }, g);
        else el("line", { x1: x + 8, y1: y + h / 2, x2: x + w - 8, y2: y + h / 2, class: "fm-aisle" }, g);
      } else {
        el("rect", { x, y, width: w, height: h, rx: 7, class: "fm-pitch" }, g);
        el("rect", { x, y, width: w, height: h, rx: 7, fill: "url(#fm-stripes)", class: "fm-lawn-stripes" }, g);
        const m = 5, cx = x + w / 2, cy = y + h / 2, box = Math.min(h * 0.55, 30);
        el("rect", { x: x + m, y: y + m, width: w - 2 * m, height: h - 2 * m, rx: 2, class: "fm-pitch-line" }, g);
        el("line", { x1: cx, y1: y + m, x2: cx, y2: y + h - m, class: "fm-pitch-line" }, g);
        el("circle", { cx, cy, r: Math.min(h / 2 - m - 2, 11), class: "fm-pitch-line" }, g);
        el("rect", { x: x + m, y: cy - box / 2, width: Math.min(16, w * 0.1), height: box, class: "fm-pitch-line" }, g);
        el("rect", { x: x + w - m - Math.min(16, w * 0.1), y: cy - box / 2, width: Math.min(16, w * 0.1), height: box, class: "fm-pitch-line" }, g);
      }
    });
    areaLabels.forEach(({ p, cx, cy }) => {
      el("text", { x: cx, y: cy + 3.5, "text-anchor": "middle", class: "fm-area-label", "data-kind": p.kind }, layers.ground).textContent = p.name.toUpperCase();
    });

    // Roads: one smooth network (kerb, white surface, faint centre line), carried out through each gate
    const gates = places.filter((p) => p.kind === "gate");
    const outside = gates.map((p) => [N[p.door], [N[p.door][0], 440]]);
    const d = [...segs, ...outside].map(([a, b]) => `M${a[0]},${a[1]}L${b[0]},${b[1]}`).join("");
    ["fm-road-kerb", "fm-road", "fm-road-line"].forEach((cls) => el("path", { d, class: cls }, layers.roads));

    // Buildings: raised blocks with a lit roof, a front wall with windows and a soft shadow
    const liveFor = {};
    places.filter((p) => solidKinds.has(p.kind)).forEach((p) => {
      const [x, y, w, h] = p.box, depth = p.kind === "block" ? 9 : 7, roofH = h - depth;
      el("rect", { x: x + 3, y: y + 6, width: w, height: h, rx: 5, class: "fm-bshadow", filter: "url(#fm-soft)" }, layers.shadows);
      const live = liveState(p.zone);
      if (live) {
        liveFor[p.name] = live;
        const glow = el("ellipse", { cx: x + w / 2, cy: y + h / 2, rx: w / 2 + 12, ry: h / 2 + 12, class: "fm-live-glow",
                                     filter: "url(#fm-blur)", "data-level": live.level }, layers.glow);
        liveNodes.push({ els: [glow], zone: p.zone });
      }
      const g = placeGroup(p, layers.buildings);
      el("rect", { x, y: y + roofH - 3, width: w, height: depth + 3, rx: 3, class: "fm-bwall" }, g);
      for (let wx = x + 6; wx <= x + w - 9; wx += 8) el("rect", { x: wx, y: y + roofH + 1.5, width: 3.2, height: depth - 4, rx: 0.8, class: "fm-window" }, g);
      el("rect", { x, y, width: w, height: roofH, rx: 4, class: "fm-roof" }, g);
      el("rect", { x: x + 3.5, y: y + 3.5, width: w - 7, height: roofH - 7, rx: 2.5, class: "fm-parapet" }, g);
      if (p.kind === "block") {          // the Main block is a ring of rooms round a courtyard: show it from above
        const cw = w * 0.46, ch = roofH * 0.34;
        el("rect", { x: x + (w - cw) / 2, y: y + 8, width: cw, height: ch, rx: 2, class: "fm-courtyard" }, g);
      }
    });

    // Gates: two pillars and an arch over the road where it leaves the campus
    gates.forEach((p) => {
      const cx = N[p.door][0], g = placeGroup(p, layers.buildings), lb = LAND_BOTTOM;
      el("rect", { x: cx - 26, y: lb - 14, width: 52, height: 34, fill: "transparent" }, g);       // easy to tap
      el("path", { d: `M${cx - 13},${lb - 5} Q${cx},${lb - 17} ${cx + 13},${lb - 5}`, class: "fm-gate-arch" }, g);
      [-1, 1].forEach((s) => {
        el("rect", { x: cx + s * 13 - 4, y: lb - 7, width: 8, height: 12, rx: 1.5, class: "fm-pillar" }, g);
        el("rect", { x: cx + s * 13 - 5, y: lb - 9, width: 10, height: 3.5, rx: 1, class: "fm-pillar-cap" }, g);
      });
      el("text", { x: cx, y: 432, "text-anchor": "middle", class: "fm-gate-label" }, g).textContent = p.name.toUpperCase();
    });

    // Compass
    const c = el("g", { class: "fm-compass", transform: "translate(628 48)", "aria-hidden": "true" });
    el("circle", { r: 15 }, c);
    el("path", { d: "M0,-11 L3.6,0 L-3.6,0 Z", class: "fm-needle-n" }, c);
    el("path", { d: "M0,11 L3.6,0 L-3.6,0 Z", class: "fm-needle-s" }, c);
    el("text", { y: -19, "text-anchor": "middle" }, c).textContent = "N";

    // Walking route from the Main Gate, with a pin on the door
    let pinAt = null;
    if (target && target.floor === CAMPUS) {
      const p = places.find((q) => q.name === target.name);
      const pts = p && roadPath(GROUNDS.start, p.door);
      if (pts && pts.length > 1) {
        const points = pts.map((q) => q.join(",")).join(" ");
        el("polyline", { points, class: "fm-route-casing", "aria-hidden": "true" }, layers.route);
        el("polyline", { points, class: "fm-route fm-route-campus" + (reduceMotion ? "" : " is-moving"), "aria-hidden": "true" }, layers.route);
        el("circle", { cx: pts[0][0], cy: pts[0][1], r: 9, class: "fm-you-ring" + (reduceMotion ? "" : " is-moving") }, layers.pins);
        el("circle", { cx: pts[0][0], cy: pts[0][1], r: 5.5, class: "fm-you" }, layers.pins);
        pinAt = pts[pts.length - 1];
      }
    }

    // Name labels: dark signboard pills with an icon (and the live crowd level under the Library and Canteen)
    places.filter((p) => solidKinds.has(p.kind) || (p.kind === "open" && p.icon)).forEach((p) => {
      const [x, y, w, h] = p.box, roofH = solidKinds.has(p.kind) ? h - (p.kind === "block" ? 9 : 7) : h;
      const live = liveFor[p.name];
      const cy = p.kind === "block" ? y + roofH * 0.74 : y + roofH / 2;
      const g = clickable(el("g", { class: "fm-pill" + (isTarget(p) ? " is-target" : ""), "aria-hidden": "true" }, layers.labels), p);
      const bg = el("rect", {}, g);
      const name = el("text", { class: "fm-pill-name" }, g);
      name.textContent = p.name;
      const nameW = textWidth(name, p.name.length * 6.1);
      const icon = ICONS[p.icon] ? 19 : 0;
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
      const W = Math.max(line1W, statusW) + 16, H = status ? 34 : 22;
      const left = clamp(x + w / 2 - W / 2, 4, 656 - W), top = cy - H / 2, mid = status ? top + 12 : cy;
      Object.entries({ x: left, y: top, width: W, height: H, rx: status ? 10 : 11, class: "fm-pill-bg" }).forEach(([k, v]) => bg.setAttribute(k, v));
      let at = left + (W - line1W) / 2;
      if (icon) {
        el("circle", { cx: at + 7.5, cy: mid, r: 7.5, class: "fm-pill-icon-bg" }, g);
        const ic = el("g", { class: "fm-pill-icon", transform: `translate(${at + 7.5} ${mid}) scale(0.92)` }, g);
        ic.innerHTML = ICONS[p.icon];
        at += icon;
      }
      name.setAttribute("x", at);
      name.setAttribute("y", mid + 3.6);
      at += nameW;
      if (chip) {
        el("rect", { x: at + 6, y: mid - 7.5, width: chipW, height: 15, rx: 7.5, class: "fm-pill-chip" }, g);
        chip.setAttribute("x", at + 6 + chipW / 2);
        chip.setAttribute("y", mid + 3);
        g.appendChild(chip);
      }
      if (status) {
        status.setAttribute("x", left + W / 2);
        status.setAttribute("y", top + 27.5);
        liveNodes.push({ els: [g], label: status, zone: p.zone });
      }
    });

    if (pinAt) {                      // the door you walk to: a ring and dot (the building itself is lit up)
      const [px, py] = pinAt;
      el("circle", { cx: px, cy: py, r: 8.5, class: "fm-goal-ring" }, layers.pins);
      el("circle", { cx: px, cy: py, r: 4.6, class: "fm-goal" }, layers.pins);
    }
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
