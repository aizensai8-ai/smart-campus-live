// floormap.js - the "Find a room" map. Draws each floor of the main block from campus_map.json (sent in the page),
// lets people search a room or tap one, and draws a dotted walking route from the main entrance / nearest stairs.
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
  const input = document.getElementById("fm-search");
  const results = document.getElementById("fm-results");
  const title = document.getElementById("fm-title");
  const sub = document.getElementById("fm-sub");
  const steps = document.getElementById("fm-steps");
  const scroller = document.getElementById("fm-scroll");
  const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  let floorIndex = 0;
  let target = null;          // {floor: index, name}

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

  function draw() {
    const floor = MAP.floors[floorIndex];
    svg.innerHTML = "";
    const grid = el("g", { class: "fm-grid" });
    for (let x = 20; x < 660; x += 24) el("line", { x1: x, y1: 0, x2: x, y2: 440 }, grid);
    for (let y = 8; y < 440; y += 24) el("line", { x1: 0, y1: y, x2: 660, y2: y }, grid);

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
    lift.querySelectorAll("button").forEach((b, i) => {
      b.classList.toggle("is-on", i === floorIndex);
      b.setAttribute("aria-pressed", i === floorIndex ? "true" : "false");
    });
  }

  // ---------- picking a room ----------
  function clearTarget(heading, note) {
    target = null;
    draw();
    title.textContent = heading;
    sub.textContent = note;
    steps.innerHTML = "";
  }

  function select(index, name, jump) {
    floorIndex = index;
    target = { floor: index, name };
    draw();
    const floor = MAP.floors[index];
    const room = layout(floor).find((r) => r.name === name);
    title.textContent = `${name} · ${floor.name}`;
    sub.textContent = `${MAP.building}, ${SIDE_TEXT[room.side]}.`;
    const list = [MAP.entrance];
    if (index > 0 && target.stairs) list.push(`Take the ${target.stairs.name} up to the ${floor.name}`);
    list.push(`Follow the dotted line to ${name}`);
    steps.innerHTML = "";
    list.forEach((text, i) => {
      const li = document.createElement("li");
      const n = document.createElement("span");
      n.className = "fm-step-no";
      n.textContent = String(i + 1).padStart(2, "0");
      li.append(n, document.createTextNode(text));
      steps.appendChild(li);
    });
    if (scroller && scroller.scrollWidth > scroller.clientWidth) {     // phones: bring the room into view
      const frac = (room.x + room.w / 2) / 660;
      scroller.scrollTo({ left: frac * scroller.scrollWidth - scroller.clientWidth / 2, behavior: reduceMotion || jump ? "auto" : "smooth" });
    }
  }

  const squash = (s) => (s || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
  const FILLER = /\b(where|is|the|room|no|number|find|show|me|of|a|an|please|located|location)\b/gi;
  function search(query) {
    const q = squash(query.replace(FILLER, " "));
    if (q.length < 2) return [];
    const found = new Map();
    MAP.floors.forEach((floor, index) => {
      ["back", "front", "left", "right"].forEach((side) => (floor[side] || []).forEach((r) => {
        const names = [r.name, ...(r.also || [])].map(squash);
        // 3 = exactly this room's own name ("lab 208"); 2 = a good match (name or nickname); 1 = loose match.
        // Rooms with numbers never match loosely, so "lab 208" does not also find "Lab 2".
        let score = 0;
        names.forEach((n, i) => {
          const s = n === q ? (i === 0 ? 3 : 2) : n.includes(q) ? 2 : (q.length > 3 && !/\d/.test(n) && q.includes(n) ? 1 : 0);
          score = Math.max(score, s);
        });
        const key = index + "|" + r.name;
        if (score && (!found.has(key) || found.get(key).score < score)) found.set(key, { floor: index, name: r.name, score });
      }));
    });
    return [...found.values()].sort((a, b) => b.score - a.score || a.floor - b.floor).slice(0, 8);   // same match: lower floor first
  }

  function showResults(query, jump) {
    results.innerHTML = "";
    if (!query.trim()) return;
    const hits = search(query);
    if (!hits.length) {
      const p = document.createElement("p");
      p.className = "fm-none";
      p.textContent = `No room called "${query.trim()}" in the ${MAP.building} yet. Try a number like 208, or ask Bella.`;
      results.appendChild(p);
      clearTarget(`Not in the ${MAP.building}`, "This map shows the rooms of the main block. Ask Bella about other buildings.");
      return;
    }
    hits.forEach((h, i) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "fm-chip" + (i === 0 ? " is-picked" : "");
      b.textContent = `${h.name} · ${MAP.floors[h.floor].name}`;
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
    b.addEventListener("click", () => { floorIndex = i; draw(); });
    lift.appendChild(b);
  });
  let timer = null;
  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => showResults(input.value), 180); });
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); clearTimeout(timer); showResults(input.value); } });

  window.FloorMap = {
    show(name, jump) {
      const hits = search(name);
      if (!hits.length) return false;
      input.value = hits[0].name;
      showResults(hits[0].name, jump);
      return true;
    },
  };

  draw();
  const fromLink = decodeURIComponent((location.hash.match(/^#room=(.+)$/) || [])[1] || "");
  // A link like /#room=Lab%20208 (for Bella's "Show on map" later) opens the map at that room
  if (fromLink && window.FloorMap.show(fromLink, true)) {
    window.addEventListener("load", () => setTimeout(() => {      // after the browser restores the old scroll spot
      const section = document.getElementById("find-room");
      const bar = document.querySelector(".topbar");                 // keep the search box clear of the sticky top bar
      const y = section.getBoundingClientRect().top + window.scrollY - (bar ? bar.offsetHeight : 70) - 12;
      window.scrollTo({ top: y });
    }, 200));
  }
})();
