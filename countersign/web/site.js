/* Countersign site motion. The demo itself lives in app.js; nothing here is required for it to work. */
(() => {
  const d = document.documentElement;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const fine = matchMedia("(pointer: fine)").matches;
  const mouse = { x: 0, y: 0, tx: 0, ty: 0 };

  addEventListener("pointermove", (e) => {
    mouse.tx = (e.clientX / innerWidth) * 2 - 1;
    mouse.ty = (e.clientY / innerHeight) * 2 - 1;
  }, { passive: true });

  /* ---------- The row field: every point is a cell, every line of points a table row.
     A beam sweeps the rows; each row it passes lights up as matching the rule (teal) or not (pink). ---------- */
  function field() {
    const canvas = document.getElementById("field");
    if (!canvas) return;
    const gl = canvas.getContext("webgl", { antialias: false, alpha: true, powerPreference: "high-performance" });
    if (!gl) { d.classList.add("no-gl"); return; }

    const VS = `
      attribute vec3 a_p;
      uniform float u_t, u_aspect, u_dpr, u_rows, u_h;
      uniform vec2 u_m;
      varying vec3 v_c; varying float v_a;
      float hash(float n) { return fract(sin(n * 127.1 + 11.7) * 43758.5453); }
      void main() {
        float row = floor(a_p.y * (u_rows - 1.0) + 0.5);
        float x = (a_p.x - 0.5) * 44.0;
        float z = -1.2 - a_p.y * 30.0;
        float y = -1.55 + 0.22 * sin(x * 0.33 + u_t * 0.7) + 0.18 * cos(z * 0.31 - u_t * 0.5) + 0.05 * sin(x * 1.7 + z * 1.3 + u_t);
        float cycle = 10.0;
        float ph = fract(u_t / cycle);
        float bz = -1.0 - ph * 36.0;
        float dz = z - bz;
        float bad = step(hash(row), 0.12);
        vec3 okc = vec3(0.24, 0.95, 0.78);
        vec3 badc = vec3(1.0, 0.36, 0.54);
        vec3 base = vec3(0.42, 0.38, 1.0) * 0.55;
        float fade = 1.0 - smoothstep(0.86, 1.0, ph);
        float checked = step(0.0, dz) * fade;
        float fresh = exp(-max(dz, 0.0) * 0.30);
        float beam = exp(-abs(dz) * 2.2) * fade;
        vec3 col = mix(base, mix(okc, badc, bad) * (0.75 + 1.15 * fresh), checked);
        col += vec3(0.86, 0.82, 1.0) * beam * 1.9;
        y += bad * checked * 0.10 * fresh;
        vec3 p = vec3(x, y, z);
        float yaw = u_m.x * 0.10;
        float pitch = 0.27 + u_m.y * 0.04;
        p.z += 12.0;
        float cy = cos(yaw), sy = sin(yaw);
        p.xz = mat2(cy, -sy, sy, cy) * p.xz;
        p.z -= 12.0;
        float cp = cos(pitch), sp = sin(pitch);
        p.yz = mat2(cp, sp, -sp, cp) * p.yz;
        float w = -p.z;
        gl_Position = vec4(p.x * 1.9 / u_aspect, p.y * 1.9, 0.0, max(w, 0.001));
        vec2 ndc = gl_Position.xy / gl_Position.w;
        vec2 dm = (ndc - vec2(u_m.x, -u_m.y)) * vec2(u_aspect, 1.0);
        float lens = exp(-dot(dm, dm) * 6.0);
        col += vec3(0.55, 0.48, 1.0) * lens * 0.9;
        float size = (2.4 + 1.8 * a_p.z) * u_dpr * (u_h / 900.0) * 7.5 / max(w, 0.5);
        gl_PointSize = clamp(size + (beam * 3.0 + lens * 2.0) * u_dpr, 1.0, 7.0 * u_dpr);
        float fog = smoothstep(-31.5, -9.0, z);
        float edge = 1.0 - smoothstep(0.34, 0.5, abs(a_p.x - 0.5));
        v_a = fog * edge * (0.5 + 0.5 * a_p.z) * step(0.1, w);
        v_c = col;
      }`;
    const FS = `
      precision mediump float;
      varying vec3 v_c; varying float v_a;
      void main() {
        float r = length(gl_PointCoord - 0.5);
        float a = smoothstep(0.5, 0.06, r) * v_a;
        gl_FragColor = vec4(v_c * a, a);
      }`;
    const sh = (type, src) => { const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s); if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s)); return s; };
    let prog;
    try {
      prog = gl.createProgram();
      gl.attachShader(prog, sh(gl.VERTEX_SHADER, VS));
      gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FS));
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
    } catch (e) { console.warn("field:", e); d.classList.add("no-gl"); return; }
    gl.useProgram(prog);

    const small = innerWidth < 700;
    const COLS = small ? 120 : 240, ROWS = small ? 70 : 120;
    const pts = new Float32Array(COLS * ROWS * 3);
    let k = 0;
    for (let r = 0; r < ROWS; r++) for (let c = 0; c < COLS; c++) { pts[k++] = c / (COLS - 1); pts[k++] = r / (ROWS - 1); pts[k++] = Math.random(); }
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, pts, gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(prog, "a_p");
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 3, gl.FLOAT, false, 0, 0);
    const U = Object.fromEntries(["u_t", "u_aspect", "u_dpr", "u_rows", "u_h", "u_m"].map((n) => [n, gl.getUniformLocation(prog, n)]));
    gl.uniform1f(U.u_rows, ROWS);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE);
    gl.clearColor(0, 0, 0, 0);

    let dpr = 1;
    const resize = () => {
      dpr = Math.min(devicePixelRatio || 1, 1.75);
      const w = canvas.clientWidth, h = canvas.clientHeight;
      canvas.width = Math.max(1, Math.round(w * dpr)); canvas.height = Math.max(1, Math.round(h * dpr));
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.uniform1f(U.u_aspect, w / Math.max(h, 1));
      gl.uniform1f(U.u_dpr, dpr);
      gl.uniform1f(U.u_h, h);
    };
    const draw = (t) => {
      mouse.x += (mouse.tx - mouse.x) * 0.04; mouse.y += (mouse.ty - mouse.y) * 0.04;
      gl.uniform1f(U.u_t, t);
      gl.uniform2f(U.u_m, mouse.x, mouse.y);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.drawArrays(gl.POINTS, 0, COLS * ROWS);
    };
    resize();
    addEventListener("resize", () => { resize(); if (reduce) draw(4.6); });
    if (reduce) { draw(4.6); return; }

    let visible = true, raf = 0;
    const t0 = performance.now();
    const loop = (now) => { raf = requestAnimationFrame(loop); draw((now - t0) / 1000 + 1.2); };
    new IntersectionObserver(([e]) => {
      visible = e.isIntersecting;
      if (visible && !document.hidden && !raf) raf = requestAnimationFrame(loop);
      if (!visible) { cancelAnimationFrame(raf); raf = 0; }
    }).observe(canvas.parentElement);
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) { cancelAnimationFrame(raf); raf = 0; } else if (visible && !raf) raf = requestAnimationFrame(loop);
    });
  }

  /* ---------- Page motion ---------- */
  function motion() {
    const { gsap, ScrollTrigger, SplitText } = window;
    const bar = document.querySelector(".bar");
    const onScroll = () => bar.classList.toggle("scrolled", scrollY > 24);
    addEventListener("scroll", onScroll, { passive: true }); onScroll();

    document.querySelectorAll(".spot").forEach((card) => card.addEventListener("pointermove", (e) => {
      const r = card.getBoundingClientRect();
      card.style.setProperty("--mx", `${e.clientX - r.left}px`);
      card.style.setProperty("--my", `${e.clientY - r.top}px`);
    }));

    if (reduce || !gsap || !ScrollTrigger) {
      d.classList.remove("anim"); d.classList.add("ready", "no-pin");
      return;
    }
    gsap.registerPlugin(ScrollTrigger);
    if (SplitText) gsap.registerPlugin(SplitText);

    if (window.Lenis) {
      const lenis = new window.Lenis({ lerp: 0.1, anchors: true });
      lenis.on("scroll", ScrollTrigger.update);
      gsap.ticker.add((t) => lenis.raf(t * 1000));
      gsap.ticker.lagSmoothing(0);
      window.__lenis = lenis;
    }

    if (fine) {
      const glow = document.querySelector(".cursor-glow");
      const gx = gsap.quickTo(glow, "x", { duration: 0.9, ease: "power3" }), gy = gsap.quickTo(glow, "y", { duration: 0.9, ease: "power3" });
      addEventListener("pointermove", (e) => { d.classList.add("has-pointer"); gx(e.clientX); gy(e.clientY); }, { passive: true });
      document.querySelectorAll(".magnetic").forEach((b) => {
        /* CSS translate, not a GSAP tween: a second tween on the same element would cancel its entrance. */
        b.addEventListener("pointermove", (e) => { const r = b.getBoundingClientRect(); b.style.translate = `${((e.clientX - r.left - r.width / 2) * 0.28).toFixed(1)}px ${((e.clientY - r.top - r.height / 2) * 0.4).toFixed(1)}px`; });
        b.addEventListener("pointerleave", () => { b.style.translate = "0px 0px"; });
      });
    }

    const intro = () => {
      const headline = document.getElementById("headline");
      const em = headline.querySelector("em");
      let chars = [], l2chars = [];
      if (SplitText) {
        const split = SplitText.create(".headline .l1, .headline .l2", { type: "words,chars", charsClass: "char" });
        chars = split.chars;
        l2chars = [...headline.querySelectorAll(".l2 .char")];
        headline.classList.add("split");
        /* One continuous gradient per visual line, even though every letter is its own box. */
        const paintEm = () => {
          const cs = [...em.querySelectorAll(".char")].map((c) => ({ c, r: c.getBoundingClientRect() }));
          const lines = new Map();
          cs.forEach((x) => { const k = Math.round(x.r.top / 10); const l = lines.get(k) || { min: Infinity, max: -Infinity }; l.min = Math.min(l.min, x.r.left); l.max = Math.max(l.max, x.r.right); lines.set(k, l); });
          cs.forEach(({ c, r }) => { const l = lines.get(Math.round(r.top / 10)); c.style.setProperty("--gw", `${l.max - l.min}px`); c.style.setProperty("--gx", `${l.min - r.left}px`); });
        };
        paintEm();
        let rt; addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(paintEm, 150); });
      }
      d.classList.add("ready");
      gsap.set([".hero-inner > *"], { opacity: 1 });
      const sig = document.getElementById("sigpath");
      const L = sig.getTotalLength();
      gsap.set(sig, { strokeDasharray: L, strokeDashoffset: L });
      const tl = gsap.timeline({ defaults: { ease: "expo.out" } });
      tl.to(".bar", { opacity: 1, duration: 1.2 }, 0)
        .from(".chip", { y: 18, opacity: 0, duration: 1 }, 0.1);
      if (chars.length) tl.from(chars, { yPercent: 118, rotateX: -80, opacity: 0, transformPerspective: 700, transformOrigin: "50% 100%", duration: 1.35, stagger: 0.024 }, 0.15);
      else tl.from(headline, { y: 40, opacity: 0, duration: 1.2 }, 0.15);
      tl.to(sig, { strokeDashoffset: 0, duration: 2.1, ease: "power2.inOut" }, 0.85)
        .from(".lead", { y: 24, opacity: 0, filter: "blur(10px)", duration: 1.2 }, 1.0)
        .from(".cta .btn", { y: 22, opacity: 0, duration: 1.1, stagger: 0.09 }, 1.15)
        .to(".legend", { opacity: 1, duration: 1.2 }, 1.5);
      if (l2chars.length) {
        const scan = gsap.timeline({ repeat: -1, repeatDelay: 4.5, delay: 2.2 });
        l2chars.forEach((c, i) => { scan.call(() => c.classList.add("lit"), null, i * 0.065); scan.call(() => c.classList.remove("lit"), null, i * 0.065 + 0.55); });
      }
    };
    (document.fonts && document.fonts.ready ? document.fonts.ready : Promise.resolve()).then(intro);

    /* Hero recedes as you scroll past it. */
    gsap.to(".hero-inner", { yPercent: -14, opacity: 0.15, ease: "none", scrollTrigger: { trigger: ".hero", start: "top top", end: "bottom top", scrub: true } });
    gsap.to(".field", { opacity: 0.35, scale: 1.06, ease: "none", scrollTrigger: { trigger: ".hero", start: "top top", end: "bottom top", scrub: true } });

    /* Marquee leans with scroll speed. */
    const mq = document.querySelector(".marquee");
    if (mq && window.__lenis) {
      const skew = gsap.quickTo(mq, "skewX", { duration: 0.5, ease: "power3" });
      window.__lenis.on("scroll", (l) => skew(gsap.utils.clamp(-7, 7, -l.velocity * 0.35)));
    }

    /* Section reveals, in batches so cards cascade. */
    ScrollTrigger.batch(".reveal", {
      start: "top 88%", once: true,
      onEnter: (els) => gsap.fromTo(els, { y: 56, opacity: 0, filter: "blur(10px)" }, { y: 0, opacity: 1, filter: "blur(0px)", duration: 1.25, ease: "expo.out", stagger: 0.1, clearProps: "filter" }),
    });

    /* Counters: 21 stale merges counting down to 0 is the point of the third card. */
    document.querySelectorAll(".count[data-to]").forEach((el) => {
      const to = Number(el.dataset.to), from = Number(el.dataset.from || 0), o = { v: from };
      el.textContent = String(from);
      ScrollTrigger.create({ trigger: el, start: "top 90%", once: true, onEnter: () => gsap.to(o, { v: to, duration: to > 50 ? 2.2 : 1.6, ease: "power3.out", onUpdate: () => { el.textContent = String(Math.round(o.v)); } }) });
    });

    /* The pipeline: pinned while the four steps light up in order. */
    const mm = gsap.matchMedia();
    mm.add("(min-width: 901px)", () => {
      const lit = document.getElementById("wire-lit");
      const nodes = [...document.querySelectorAll(".node")], steps = [...document.querySelectorAll(".steps-4 li")];
      const set = (p) => {
        lit.style.setProperty("--p", p.toFixed(4));
        nodes.forEach((n, i) => n.classList.toggle("on", p >= i / 3 - 0.004));
        steps.forEach((s, i) => s.classList.toggle("on", p >= i / 3 - 0.004));
      };
      set(0);
      ScrollTrigger.create({ trigger: ".how-sticky", start: "top top", end: "+=1500", pin: true, scrub: true,
        onUpdate: (s) => set(gsap.utils.clamp(0, 1, (s.progress - 0.06) / 0.82)) });
      return () => set(1);
    });
    /* The console tilts up into place. */
    gsap.fromTo(".console", { y: 90, rotateX: 14, opacity: 0.35, transformPerspective: 1800, transformOrigin: "50% 0%" },
      { y: 0, rotateX: 0, opacity: 1, ease: "none", scrollTrigger: { trigger: ".console", start: "top 98%", end: "top 50%", scrub: 0.8 } });

    /* Footer wordmark rises. */
    gsap.fromTo(".wordmark", { yPercent: 40 }, { yPercent: 0, ease: "none", scrollTrigger: { trigger: ".foot", start: "top bottom", end: "bottom bottom", scrub: true } });

    addEventListener("load", () => ScrollTrigger.refresh());
  }

  /* ---------- Phone menu ---------- */
  function menu() {
    const btn = document.querySelector(".burger"), m = document.getElementById("menu");
    if (!btn || !m) return;
    const set = (open) => {
      d.classList.toggle("menu-open", open);
      btn.setAttribute("aria-expanded", String(open));
      btn.setAttribute("aria-label", open ? "Close menu" : "Open menu");
      m.setAttribute("aria-hidden", String(!open));
      m.toggleAttribute("inert", !open);
      if (window.__lenis) (open ? window.__lenis.stop() : window.__lenis.start());
      if (open) setTimeout(() => m.querySelector("a")?.focus({ preventScroll: true }), 150);
    };
    btn.addEventListener("click", () => set(!d.classList.contains("menu-open")));
    m.querySelectorAll("a").forEach((a) => a.addEventListener("click", () => set(false)));
    addEventListener("keydown", (e) => { if (e.key === "Escape" && d.classList.contains("menu-open")) { set(false); btn.focus(); } });
    matchMedia("(min-width: 901px)").addEventListener("change", (e) => { if (e.matches) set(false); });
  }

  /* ---------- Phone "How it works": a rail that fills as you scroll; each circle lights as it passes.
     Plain scroll events, no GSAP, so it also works with reduced motion (it only changes colour). ---------- */
  function rail() {
    const wrap = document.querySelector(".steps-wrap");
    if (!wrap) return;
    const r = wrap.querySelector(".rail"), lit = document.getElementById("rail-lit"), steps = [...wrap.querySelectorAll(".steps-4 li")];
    const mq = matchMedia("(max-width: 900px)"), C = 42; /* circle centre, from the top of each card */
    let frame = 0;
    const layout = () => {
      r.style.top = `${steps[0].offsetTop + C}px`;
      r.style.height = `${steps[steps.length - 1].offsetTop - steps[0].offsetTop}px`;
    };
    const update = () => {
      frame = 0;
      if (!mq.matches) return;
      const line = innerHeight * 0.62, b = r.getBoundingClientRect();
      lit.style.setProperty("--p", (b.height ? Math.min(1, Math.max(0, (line - b.top) / b.height)) : 0).toFixed(4));
      steps.forEach((s) => s.classList.toggle("on", s.getBoundingClientRect().top + C <= line));
    };
    const tick = () => { if (!frame) frame = requestAnimationFrame(update); };
    const refresh = () => { if (mq.matches) { layout(); update(); } };
    addEventListener("scroll", tick, { passive: true });
    addEventListener("resize", () => { if (mq.matches) layout(); tick(); });
    mq.addEventListener("change", refresh);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(refresh);
    addEventListener("load", refresh);
    refresh();
  }

  try { menu(); } catch (e) { console.warn(e); }
  try { rail(); } catch (e) { console.warn(e); }
  try { field(); } catch (e) { console.warn(e); d.classList.add("no-gl"); }
  try { motion(); } catch (e) { console.warn(e); d.classList.remove("anim"); }
})();
