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
    liveNodes.forEach(({ g, label, zone }) => {
      const s = liveState(zone);
      if (!s) return;
      if (g.getAttribute("data-level") !== s.level) g.setAttribute("data-level", s.level);
      if (label.textContent !== s.short) label.textContent = s.short;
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

  function drawCampus() {
    const roads = el("g", { class: "fm-roads", "aria-hidden": "true" });
    ["fm-road-edge", "fm-road", "fm-road-mid"].forEach((cls) => GROUNDS.roads.forEach(([a, b]) => {
      const [x1, y1] = GROUNDS.nodes[a], [x2, y2] = GROUNDS.nodes[b];
      el("line", { x1, y1, x2, y2, class: cls }, roads);
    }));
    const compass = el("g", { class: "fm-compass", transform: "translate(622 48)", "aria-hidden": "true" });
    el("circle", { r: 16 }, compass);
    el("path", { d: "M0,-11 L4.5,2 L0,-1.5 L-4.5,2 Z" }, compass);
    el("text", { y: -21, "text-anchor": "middle" }, compass).textContent = "N";

    const order = { green: 0, open: 1, building: 2, block: 2, gate: 3 };
    [...GROUNDS.places].sort((a, b) => order[a.kind] - order[b.kind]).forEach((p) => {
      const [x, y, w, h] = p.box, cx = x + w / 2, cy = y + h / 2;
      const hit = target && target.floor === CAMPUS && target.name === p.name;
      const g = el("g", { class: "fm-place" + (hit ? " is-target" : ""), "data-kind": p.kind, tabindex: "0", role: "button",
                          "aria-label": p.kind === "block" ? `${p.name}: open its floor plan` : `${p.name}, campus` });
      el("rect", { x, y, width: w, height: h, rx: p.kind === "gate" ? h / 2 : 5 }, g);
      if (p.kind === "green") {         // a few trees, same spots every time, kept clear of the name
        const count = Math.min(22, Math.floor((w * h) / 1300));
        const rnd = (n) => { const v = Math.sin(n * 12.9898 + x * 0.37 + y * 0.11) * 43758.5453; return v - Math.floor(v); };
        for (let i = 0; i < count; i++) {
          const tx = x + 12 + rnd(i + 1) * (w - 24), ty = y + 12 + rnd(i + 101) * (h - 24);
          if (Math.abs(tx - cx) < 52 && Math.abs(ty - cy) < 14) continue;
          el("circle", { cx: tx, cy: ty, r: 3.4, class: "fm-tree" }, g);
        }
      }
      const caps = p.kind === "open" || p.kind === "green" || p.kind === "gate";
      const lines = wrap(caps ? p.name.toUpperCase() : p.name, w, caps ? 7.6 : 6.4);
      const live = liveState(p.zone);
      const shift = live ? -5 : p.kind === "block" ? -6 : 0;
      lines.forEach((line, i) => {
        el("text", { x: cx, y: cy + 4 + shift + (i - (lines.length - 1) / 2) * 13, "text-anchor": "middle",
                     class: caps ? "fm-place-caps" : "fm-place-name" }, g).textContent = line;
      });
      if (p.kind === "block") el("text", { x: cx, y: cy + 17, "text-anchor": "middle", class: "fm-place-hint" }, g).textContent = "TAP FOR FLOORS";
      if (live) {
        g.setAttribute("data-level", live.level);
        el("circle", { cx: x + w - 9, cy: y + 9, r: 9, class: "fm-live-halo" }, g);
        el("circle", { cx: x + w - 9, cy: y + 9, r: 4, class: "fm-live-dot" }, g);
        const label = el("text", { x: cx, y: y + h - 6, "text-anchor": "middle", class: "fm-live-text" }, g);
        label.textContent = live.short;
        liveNodes.push({ g, label, zone: p.zone });
      }
      const pick = () => (p.kind === "block" ? openBlock(0) : select(CAMPUS, p.name));
      g.addEventListener("click", pick);
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
    });

    if (target && target.floor === CAMPUS) {
      const p = GROUNDS.places.find((q) => q.name === target.name);
      const pts = p && roadPath(GROUNDS.start, p.door);
      if (pts && pts.length > 1) {
        el("polyline", { points: pts.map((q) => q.join(",")).join(" "), class: "fm-route" + (reduceMotion ? "" : " is-moving"), "aria-hidden": "true" });
        el("circle", { cx: pts[0][0], cy: pts[0][1], r: 5.5, class: "fm-you" });
        el("circle", { cx: pts[pts.length - 1][0], cy: pts[pts.length - 1][1], r: 6, class: "fm-goal" });
      }
    }
  }

  function draw() {
    svg.innerHTML = "";
    liveNodes = [];
    const grid = el("g", { class: "fm-grid" });
    for (let x = 20; x < 660; x += 24) el("line", { x1: x, y1: 0, x2: x, y2: 440 }, grid);
    for (let y = 8; y < 440; y += 24) el("line", { x1: 0, y1: y, x2: 660, y2: y }, grid);

    const campus = floorIndex === CAMPUS;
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
