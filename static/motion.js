// motion.js - scroll effects for the dashboard. Everything runs from local files (static/vendor),
// so no outside server is ever called.
// Rules: the live video is never animated; "reduce motion" users get no motion at all;
// phones get lighter effects and their normal native scrolling (no Lenis).
(function () {
  "use strict";

  // 1. The floating "Ask Bella" pill works for everyone, motion or not.
  const pill = document.getElementById("ask-pill");
  const askSection = document.getElementById("ask");
  const askInput = document.getElementById("ask-input");
  let lenis = null;

  if (pill && askSection) {
    pill.addEventListener("click", (event) => {
      event.preventDefault();
      if (lenis) lenis.scrollTo(askSection, { offset: -90 });
      else askSection.scrollIntoView({ block: "start" });
      if (askInput) askInput.focus({ preventScroll: true });
    });
    if ("IntersectionObserver" in window) {
      new IntersectionObserver((entries) => {
        pill.classList.toggle("is-hidden", entries[0].isIntersecting);
      }, { threshold: 0.25 }).observe(askSection);
    }
  }

  // 2. Motion only when the visitor allows it and GSAP loaded.
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduce || !window.gsap || !window.ScrollTrigger) return;

  const gsap = window.gsap;
  gsap.registerPlugin(window.ScrollTrigger);
  if (window.SplitText) gsap.registerPlugin(window.SplitText);
  document.documentElement.classList.add("motion-on");

  const isPhone = window.matchMedia("(max-width: 899px), (pointer: coarse)").matches;

  // 3. Smooth scrolling with Lenis: desktop mouse/trackpad only.
  if (!isPhone && window.Lenis) {
    lenis = new window.Lenis({ duration: 1.1, smoothWheel: true });
    lenis.on("scroll", window.ScrollTrigger.update);
    gsap.ticker.add((time) => lenis.raf(time * 1000));
    gsap.ticker.lagSmoothing(0);
  }

  // 4. Big headlines rise in word by word (fonts first, so lines split in the right places).
  const titles = document.querySelectorAll(".display-title");
  if (window.SplitText && titles.length) {
    const ready = document.fonts && document.fonts.ready ? document.fonts.ready : Promise.resolve();
    ready.then(() => {
      titles.forEach((title) => {
        window.SplitText.create(title, {
          type: "words",
          onSplit(self) {
            return gsap.from(self.words, {
              autoAlpha: 0, y: 18, duration: isPhone ? 0.5 : 0.8, ease: "power2.out", stagger: 0.07,
              scrollTrigger: { trigger: title, start: "top 90%", once: true },
            });
          },
        });
      });
    });
  }

  // 5. Cards and labels slide up as they scroll into view.
  //    Only text parts: the camera card's .card-body, never .video-mat / the <img> stream.
  const parts = gsap.utils.toArray(
    ".section-tag, .hero .lead, .summary .stat, .command-row > .panel-card, .grid .card .card-body"
  );
  if (!parts.length) return;
  gsap.set(parts, { autoAlpha: 0, y: isPhone ? 14 : 28 });
  window.ScrollTrigger.batch(parts, {
    start: "top 92%",
    once: true,
    onEnter: (batch) => {
      gsap.to(batch, {
        autoAlpha: 1, y: 0, duration: isPhone ? 0.45 : 0.7, ease: "power3.out",
        stagger: 0.08, overwrite: true, clearProps: "transform,opacity,visibility",
      });
      // Numbered stops "pop" onto the route as you reach them
      const stops = batch.map((el) => el.querySelector(".stop-dot")).filter(Boolean);
      if (stops.length) gsap.from(stops, { scale: 0.3, duration: 0.55, ease: "back.out(2.4)", stagger: 0.08 });
    },
  });
  // Safety net: anything already on screen but still hidden after 4 s (odd browser) is shown.
  setTimeout(() => {
    parts.forEach((el) => {
      const onScreen = el.getBoundingClientRect().top < window.innerHeight;
      if (onScreen && getComputedStyle(el).visibility === "hidden") {
        gsap.set(el, { clearProps: "transform,opacity,visibility" });
      }
    });
  }, 4000);
})();
