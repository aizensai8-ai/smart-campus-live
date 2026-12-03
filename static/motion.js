// motion.js - all scroll and entrance effects. Runs only from local files (static/vendor): no outside servers.
// Rules: the live video is never animated; "reduce motion" users get no motion at all;
// phones get light effects and their own native scrolling (no Lenis, no pinning, no 3D).
(function () {
  "use strict";
  const html = document.documentElement;

  // ---------- 1. Works for everyone: smooth jumps for the CTA links + the floating pill ----------
  const pill = document.getElementById("ask-pill");
  const askSection = document.getElementById("ask");
  const askInput = document.getElementById("ask-input");
  let lenis = null;

  function goTo(target, focusAsk, offset) {
    if (lenis) lenis.scrollTo(target, { offset: offset == null ? -84 : offset });
    else target.scrollIntoView({ block: offset == null ? "start" : "center" });
    if (focusAsk && askInput) askInput.focus({ preventScroll: true });
  }
  // Shared with map.js so tapping a map stop scrolls the same smooth way
  window.smartCampus = { goTo: (target, opts) => goTo(target, false, opts && opts.offset) };
  document.querySelectorAll('a[href="#ask"], a[href="#places"]').forEach((link) => {
    link.addEventListener("click", (event) => {
      const target = document.querySelector(link.getAttribute("href"));
      if (!target) return;
      event.preventDefault();
      goTo(target, link.getAttribute("href") === "#ask");
    });
  });

  // The pill hides while the hero (which has its own button), the Ask box or the footer is on screen.
  if (pill && "IntersectionObserver" in window) {
    const visible = new Set();
    const observer = new IntersectionObserver((entries) => {
      entries.forEach((e) => (e.isIntersecting ? visible.add(e.target) : visible.delete(e.target)));
      pill.classList.toggle("is-hidden", visible.size > 0);
    }, { threshold: 0.2 });
    [document.querySelector(".hero"), askSection, document.querySelector("footer")]
      .filter(Boolean).forEach((el) => observer.observe(el));
  }

  // ---------- 2. Motion only when the visitor allows it and GSAP loaded ----------
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const gsap = window.gsap;
  const ScrollTrigger = window.ScrollTrigger;
  if (reduce || !gsap || !ScrollTrigger) { html.classList.remove("motion-pending"); return; }
  gsap.registerPlugin(ScrollTrigger);
  if (window.SplitText) gsap.registerPlugin(window.SplitText);
  html.classList.add("motion-on");

  const isPhone = window.matchMedia("(max-width: 899px), (pointer: coarse)").matches;

  // Smooth scrolling (Lenis): desktop mouse/trackpad only
  if (!isPhone && window.Lenis) {
    lenis = new window.Lenis({ duration: 1.1, smoothWheel: true });
    lenis.on("scroll", ScrollTrigger.update);
    gsap.ticker.add((time) => lenis.raf(time * 1000));
    gsap.ticker.lagSmoothing(0);
  }

  // Thin progress line at the very top
  gsap.to(".scroll-progress", { scaleX: 1, ease: "none", scrollTrigger: { start: 0, end: "max", scrub: 0.3 } });

  // ---------- 3. Hero: headline letters flip in like a departure board ----------
  const title = document.querySelector(".hero .display-title");
  if (title && window.SplitText) {
    const ready = document.fonts && document.fonts.ready ? document.fonts.ready : Promise.resolve();
    ready.then(() => {
      window.SplitText.create(title, {
        type: "words,chars",
        onSplit(self) {
          html.classList.remove("motion-pending");   // the letters are hidden by the flip's start state now
          return gsap.from(self.chars, {
            rotationX: -95, yPercent: 30, autoAlpha: 0, transformOrigin: "50% 0% -12px",
            duration: isPhone ? 0.55 : 0.75, ease: "back.out(1.7)", stagger: isPhone ? 0.02 : 0.03,
          });
        },
      });
    });
  }
  if (!title || !window.SplitText) html.classList.remove("motion-pending");
  gsap.from([".hero-ribbon", ".hero .lead", ".hero-actions"], {
    autoAlpha: 0, y: 22, duration: 0.8, ease: "power3.out", stagger: 0.12, delay: 0.35,
    clearProps: "transform,opacity,visibility",
  });

  // ---------- 4. Live map: the route draws itself, stops pop in, a dot travels the route ----------
  const route = document.getElementById("map-route");
  if (route && route.getTotalLength) {
    const length = route.getTotalLength();
    gsap.fromTo(route, { strokeDasharray: length, strokeDashoffset: length },
      { strokeDashoffset: 0, duration: 1.8, ease: "power2.inOut", delay: 0.45 });
    gsap.from(".map-stop", { autoAlpha: 0, duration: 0.4, stagger: 0.2, delay: 0.6 });
    gsap.from(".map-stop .stop-ring, .map-stop .stop-core", {
      scale: 0, transformOrigin: "50% 50%", duration: 0.6, ease: "back.out(3)", stagger: 0.1, delay: 0.6,
    });
    const traveller = document.getElementById("map-traveller");
    if (traveller && length > 0) {
      const state = { p: 0 };
      const trip = gsap.to(state, {
        p: 1, duration: Math.max(5, length / 70), ease: "none", repeat: -1, delay: 2.3,
        onStart: () => gsap.to(traveller, { opacity: 1, duration: 0.4 }),
        onUpdate: () => {
          const pt = route.getPointAtLength(state.p * length);
          traveller.setAttribute("cx", pt.x.toFixed(1));
          traveller.setAttribute("cy", pt.y.toFixed(1));
        },
      });
      // Only travel while the map is on screen (saves battery)
      ScrollTrigger.create({ trigger: ".hero-map", start: "top bottom", end: "bottom top",
        onToggle: (self) => (self.isActive ? trip.resume() : trip.pause()) });
    }
  }

  // ---------- 5. Laptop-only depth effects ----------
  const mm = gsap.matchMedia();
  mm.add("(min-width: 900px) and (pointer: fine)", () => {
    // Hero: the map drifts slower than the page, the words fade as you leave
    gsap.to(".hero-map", { yPercent: -10, scale: 0.97, ease: "none",
      scrollTrigger: { trigger: ".hero", start: "top top", end: "bottom top", scrub: true } });
    // opacity, NOT autoAlpha: autoAlpha read the copy as invisible while the page still hid it during font
    // loading (motion-pending), so on wide screens the whole left side stayed invisible
    gsap.fromTo(".hero-copy", { yPercent: 0, opacity: 1 }, { yPercent: -18, opacity: 0.15, ease: "none", immediateRender: false,
      scrollTrigger: { trigger: ".hero", start: "top top", end: "bottom top", scrub: true } });

    // The live-numbers board tilts up into place
    gsap.from(".summary", { rotationX: 16, y: 70, transformPerspective: 1200, transformOrigin: "50% 100%", ease: "none",
      scrollTrigger: { trigger: ".summary", start: "top bottom", end: "top 60%", scrub: 0.6 } });

    // The privacy story scrolls sideways while the section is pinned
    const story = document.querySelector(".story");
    const pinBox = document.querySelector(".story-pin");
    const track = document.querySelector(".story-track");
    if (story && pinBox && track) {
      html.classList.add("story-sideways");
      let bar = story.querySelector(".story-bar");
      if (!bar) {
        bar = document.createElement("div");
        bar.className = "story-bar";
        bar.appendChild(document.createElement("i"));
        story.appendChild(bar);
      }
      const distance = () => Math.max(0, track.scrollWidth - pinBox.clientWidth);
      const sideways = gsap.timeline({
        defaults: { ease: "none" },
        scrollTrigger: { trigger: story, start: "top 76px", end: () => "+=" + distance(), pin: true, scrub: 0.8,
          invalidateOnRefresh: true },
      });
      sideways.to(track, { x: () => -distance() }, 0).to(bar.firstChild, { scaleX: 1 }, 0);
      // Each card's icon swings in as the card slides past
      track.querySelectorAll(".story-card").forEach((card) => {
        const icon = card.querySelector(".story-icon, .proof-big");
        if (!icon) return;
        gsap.from(icon, { rotate: -18, scale: 0.6, autoAlpha: 0, ease: "none",
          scrollTrigger: { trigger: card, containerAnimation: sideways, start: "left 95%", end: "left 55%", scrub: true } });
      });
    }
    return () => html.classList.remove("story-sideways");
  });

  // ---------- 6. Everyone: dark band, section stops, reveals ----------
  const band = document.querySelector(".places-band");
  if (band) {
    gsap.set(band, { "--band": 0 });
    gsap.to(band, { "--band": 1, ease: "none", scrollTrigger: { trigger: band, start: "top 88%", end: "top 40%", scrub: true } });
    ScrollTrigger.create({ trigger: band, start: "top 62%", end: "bottom top", toggleClass: { targets: band, className: "is-dark" } });
  }

  // Text parts slide up as they arrive. Camera cards: only .card-body, never the video.
  let selector = ".section-tag, .summary .stat, .command-row > .panel-card, .grid .card .card-body";
  if (!html.classList.contains("story-sideways")) selector += ", .story-card";
  const parts = gsap.utils.toArray(selector);
  if (parts.length) {
    gsap.set(parts, { autoAlpha: 0, y: isPhone ? 14 : 28 });
    ScrollTrigger.batch(parts, {
      start: "top 92%",
      once: true,
      onEnter: (batch) => {
        gsap.to(batch, { autoAlpha: 1, y: 0, duration: isPhone ? 0.45 : 0.7, ease: "power3.out",
          stagger: 0.08, overwrite: true, clearProps: "transform,opacity,visibility" });
        const stops = batch.map((el) => el.querySelector(".stop-dot")).filter(Boolean);
        if (stops.length) gsap.from(stops, { scale: 0.3, duration: 0.55, ease: "back.out(2.4)", stagger: 0.08 });
      },
    });
    // Safety net: anything already on screen but still hidden after 4 s (odd browser) is shown.
    setTimeout(() => {
      parts.forEach((el) => {
        if (el.getBoundingClientRect().top < window.innerHeight && getComputedStyle(el).visibility === "hidden") {
          gsap.set(el, { clearProps: "transform,opacity,visibility" });
        }
      });
    }, 4000);
  }

  // Live numbers flip like a departure board when they change
  const lastValue = new Map();
  const flipWatcher = new MutationObserver((mutations) => {
    for (const m of mutations) {
      const el = m.target.nodeType === 1 ? m.target : m.target.parentElement;
      if (!el || !el.classList.contains("stat-value")) continue;
      const value = el.textContent;
      if (lastValue.get(el) !== value) {
        lastValue.set(el, value);
        el.classList.remove("flip");
        void el.offsetWidth;          // restart the CSS animation
        el.classList.add("flip");
      }
    }
  });
  document.querySelectorAll(".stat-value").forEach((el) => {
    lastValue.set(el, el.textContent);
    flipWatcher.observe(el, { childList: true, characterData: true, subtree: true });
  });

  // Magnetic "Ask Bella" pill (mouse only)
  if (!isPhone && pill) {
    const xTo = gsap.quickTo(pill, "x", { duration: 0.4, ease: "power3" });
    const yTo = gsap.quickTo(pill, "y", { duration: 0.4, ease: "power3" });
    pill.addEventListener("mousemove", (e) => {
      const r = pill.getBoundingClientRect();
      xTo((e.clientX - (r.left + r.width / 2)) * 0.3);
      yTo((e.clientY - (r.top + r.height / 2)) * 0.3);
    });
    pill.addEventListener("mouseleave", () => { xTo(0); yTo(0); });
  }

  // Fonts and the map change sizes after load: re-measure pin distances once everything is in.
  window.addEventListener("load", () => ScrollTrigger.refresh());
})();
