// SVG waveform viewer: for each signal the original (PIO) above the translation (Kairos), same clock axis.
const NS = "http://www.w3.org/2000/svg";
const GUTTER = 118, ROW = 20, AMP = 13, GAP = 12, TOP = 42;

function el(name, attrs, text) {
  const e = document.createElementNS(NS, name);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (text !== undefined) e.textContent = text;
  return e;
}

function levelAt(runs, t) {
  let lo = 0, hi = runs.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (runs[mid][0] <= t) lo = mid; else hi = mid - 1;
  }
  return runs[lo][0] <= t ? runs[lo][1] : null;
}

function niceStep(span, slots) {
  const raw = Math.max(1, span / slots), p = 10 ** Math.floor(Math.log10(raw));
  return [1, 2, 5, 10].map((m) => m * p).find((s) => s >= raw);
}

export class Wave {
  constructor(box, readout, onMove) {
    Object.assign(this, { box, readout, onMove, sim: null, t0: 0, span: 100, align: 0 });
    this.svg = el("svg", { role: "img", tabindex: "0" });
    box.replaceChildren(this.svg);
    this.svg.addEventListener("pointermove", (e) => this.hover(e));
    this.svg.addEventListener("pointerleave", () => this.hover(null));
    this.svg.addEventListener("pointerdown", (e) => this.drag(e));
    this.svg.addEventListener("wheel", (e) => {
      if (e.ctrlKey || e.metaKey) { e.preventDefault(); this.zoom(e.deltaY > 0 ? 1.25 : 0.8, this.clockAt(e)); }
      else if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) { e.preventDefault(); this.pan(e.deltaX / this.px()); }
    }, { passive: false });
    this.svg.addEventListener("keydown", (e) => {
      const f = { ArrowLeft: () => this.pan(-this.span / 8), ArrowRight: () => this.pan(this.span / 8),
                  "+": () => this.zoom(0.7), "=": () => this.zoom(0.7), "-": () => this.zoom(1.4) }[e.key];
      if (f) { e.preventDefault(); f(); }
    });
    new ResizeObserver(() => this.sim && this.draw()).observe(box);
  }

  get view() { return this.sim.views[this.align]; }
  width() { return Math.max(this.box.clientWidth, 360); }
  px() { return (this.width() - GUTTER - 8) / this.span; }
  x(t) { return GUTTER + (t - this.t0) * this.px(); }
  clockAt(e) { return this.t0 + (e.clientX - this.svg.getBoundingClientRect().left - GUTTER) / this.px(); }

  show(sim) {
    this.sim = sim;
    this.align = 0;
    this.goFirst() || this.move(0, 160);
  }
  setAlign(d) { this.align = d < this.sim.views.length ? d : 0; this.draw(); }
  move(t0, span = this.span) {
    this.span = Math.min(Math.max(span, 8), this.sim.cycles);
    this.t0 = Math.min(Math.max(t0, 0), this.sim.cycles - this.span);
    this.draw();
    this.onMove?.(this);
  }
  pan(dt) { this.move(this.t0 + dt); }
  zoom(k, at = this.t0 + this.span / 2) {
    const span = Math.min(Math.max(this.span * k, 8), this.sim.cycles);
    this.move(at - (at - this.t0) * (span / this.span), span);
  }
  fit() { this.move(0, this.sim.cycles); }
  goFirst() {
    const f = this.view?.first;
    if (!f) return false;
    this.move(f.clock - 30, 90);
    return true;
  }

  // ---- drawing
  trace(runs, y, cls, shift) {
    const end = Math.min(this.t0 + this.span, this.sim.cycles), hi = y, lo = y + AMP, mid = y + AMP / 2;
    const ly = { 1: hi, 0: lo, Z: mid };
    let solid = "", floating = "", prev = null;
    for (let i = 0; i < runs.length; i++) {
      const a = runs[i][0] + shift, b = (i + 1 < runs.length ? runs[i + 1][0] : this.sim.cycles) + shift;
      if (b <= this.t0) continue;
      if (a >= end) break;
      const v = runs[i][1], xa = this.x(Math.max(a, this.t0)).toFixed(1), xb = this.x(Math.min(b, end)).toFixed(1);
      if (v === "Z") {
        if (prev !== null) solid += `V${mid}`;
        floating += `M${xa} ${mid}H${xb}`;
        prev = null;
      } else {
        solid += prev === null ? `M${xa} ${a >= this.t0 && i > 0 ? mid : ly[v]}V${ly[v]}H${xb}` : `V${ly[v]}H${xb}`;
        prev = v;
      }
    }
    return [el("path", { d: solid || "M0 0", class: `trace ${cls}` }),
            el("path", { d: floating || "M0 0", class: `trace floating ${cls}` })];
  }

  rxRow(pops, y, cls, shift) {
    const out = [];
    let lastX = -1e9;
    for (const [c, e, v] of pops) {
      const t = c + shift;
      if (t < this.t0 || t >= this.t0 + this.span) continue;
      const x = this.x(t + 0.5);
      out.push(el("circle", { cx: x, cy: y + AMP / 2, r: 4, class: `dot ${cls}` }));
      const label = "0x" + v.toString(16);
      if (x - lastX > label.length * 7 + 16) {
        out.push(el("text", { x: x + 7, y: y + AMP - 2, class: "value" }, label));
        lastX = x;
      }
    }
    return out;
  }

  draw() {
    const { sim, view } = this, W = this.width(), end = this.t0 + this.span, shift = this.align;
    const marks = [], rows = [], labels = [];
    let y = TOP;
    for (const ln of sim.lanes) {
      const single = ln.kind === "in" && (!ln.kai || JSON.stringify(ln.kai) === JSON.stringify(ln.ref) && !shift);
      const h = single || !ln.kai ? ROW : 2 * ROW;
      for (const [a, b] of view?.spans[ln.id] ?? []) {
        if (b <= this.t0 || a >= end) continue;
        const xa = this.x(Math.max(a, this.t0)), xb = this.x(Math.min(b, end));
        marks.push(el("rect", { x: xa, y: y - 4, width: Math.max(xb - xa, 1), height: h + 1, class: "differs" }));
      }
      labels.push(el("text", { x: 4, y: y + (h === ROW ? AMP - 2 : ROW + 1), class: "signal" }, ln.label));
      const who = (t, yy) => labels.push(el("text", { x: GUTTER - 8, y: yy + AMP - 2, class: "who" }, t));
      who(single && ln.kai ? "both" : "PIO", y);
      rows.push(...this.trace(ln.ref, y, ln.kind === "in" ? "input" : "pio", 0));
      if (!single && ln.kai) {
        who("Kairos", y + ROW);
        rows.push(...this.trace(ln.kai, y + ROW, ln.kind === "in" ? "input" : "kairos", shift));
      }
      y += h + GAP;
    }
    if (sim.pops.ref.length || sim.pops.kai?.length) {
      labels.push(el("text", { x: 4, y: y + (sim.pops.kai ? ROW + 1 : AMP - 2), class: "signal" }, "RX words"));
      labels.push(el("text", { x: GUTTER - 8, y: y + AMP - 2, class: "who" }, "PIO"));
      rows.push(...this.rxRow(sim.pops.ref, y, "pio", 0));
      if (sim.pops.kai) {
        labels.push(el("text", { x: GUTTER - 8, y: y + ROW + AMP - 2, class: "who" }, "Kairos"));
        rows.push(...this.rxRow(sim.pops.kai, y + ROW, "kairos", shift));
      }
      y += (sim.pops.kai ? 2 : 1) * ROW + GAP;
    }
    const H = y, axis = [];
    const step = niceStep(this.span, (W - GUTTER) / 80);
    for (let t = Math.ceil(this.t0 / step) * step; t <= end; t += step) {
      axis.push(el("line", { x1: this.x(t), x2: this.x(t), y1: TOP - 10, y2: H - 4, class: "grid" }));
      axis.push(el("text", { x: this.x(t), y: TOP - 14, class: "tick" }, String(t)));
    }
    if (sim.start > this.t0) {
      const x1 = this.x(Math.min(sim.start, end));
      axis.unshift(el("rect", { x: GUTTER, y: TOP - 10, width: x1 - GUTTER, height: H - TOP + 6, class: "init" }));
    }
    const first = view?.first, flag = [];
    if (first && first.clock >= this.t0 && first.clock <= end) {
      const x = this.x(first.clock), right = x > W - 220;
      flag.push(el("line", { x1: x, x2: x, y1: 4, y2: H - 4, class: "first" }));
      flag.push(el("text", { x: x + (right ? -6 : 6), y: 13, class: "first-label",
                             "text-anchor": right ? "end" : "start" }, `▼ first difference, clock ${first.clock}`));
    }
    this.cursor = el("line", { y1: TOP - 10, y2: H - 4, class: "cursor", visibility: "hidden" });
    this.svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    this.svg.setAttribute("width", W);
    this.svg.setAttribute("height", H);
    this.svg.setAttribute("aria-label", `Waveform, clocks ${Math.floor(this.t0)} to ${Math.ceil(end)}. ` +
      (first ? `First difference at clock ${first.clock} on ${first.what}.` : "No difference."));
    this.svg.replaceChildren(...axis, ...marks, ...rows, ...labels, ...flag, this.cursor);
  }

  // ---- interaction
  hover(e) {
    const t = e ? Math.floor(this.clockAt(e)) : -1;
    if (!this.sim || !this.cursor) return;
    const inside = e && t >= this.t0 - 1 && t >= 0 && t < this.sim.cycles && this.clockAt(e) >= this.t0;
    this.cursor.setAttribute("visibility", inside ? "visible" : "hidden");
    if (!inside) { this.readout.textContent = "Point at the waveform to read values."; return; }
    const x = this.x(t + 0.5);
    this.cursor.setAttribute("x1", x);
    this.cursor.setAttribute("x2", x);
    this.readout.textContent = `clock ${t}:  ` + this.sim.lanes.map((ln) => {
      const a = levelAt(ln.ref, t), b = ln.kai && levelAt(ln.kai, t - this.align);
      return `${ln.label} ${ln.kai && a !== b ? `${a}/${b ?? "-"}` : a}`;
    }).join("   ") + (this.sim.lanes.some((l) => l.kai) ? "   (PIO/Kairos where they differ)" : "");
  }

  drag(e) {
    if (!this.sim || e.button) return;
    const x0 = e.clientX, t0 = this.t0;
    this.svg.setPointerCapture(e.pointerId);
    const move = (m) => this.move(t0 - (m.clientX - x0) / this.px());
    const up = () => this.svg.removeEventListener("pointermove", move);
    this.svg.addEventListener("pointermove", move);
    this.svg.addEventListener("pointerup", up, { once: true });
    this.svg.addEventListener("pointercancel", up, { once: true });
  }
}

