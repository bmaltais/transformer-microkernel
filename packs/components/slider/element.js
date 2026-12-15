// <tmk-slider bind="x" min max step readout>: a native range input inside (arrows, Home, End, Page keys come with it) that stores the declared number x as it moves.
tmk.define("slider", class extends tmk.Element {
  init() {
    this.keepKids = true;      // a draw of the face leaves the input that is made here
    this.i = this.querySelector("input") || this.appendChild(document.createElement("input"));
    this.i.type = "range";
    this.o = this.hasAttribute("readout") ? this.querySelector("output") || this.appendChild(document.createElement("output")) : null;
    this.i.addEventListener("input", () => { this.paint(+this.i.value); clearTimeout(this.t); this.t = setTimeout(() => this.put(+this.i.value), 50); });
    this.i.addEventListener("change", () => { clearTimeout(this.t); this.put(+this.i.value); });
  }
  paint(v) {
    const lo = +(this.i.min || 0), hi = +(this.i.max || 100);
    this.i.style.setProperty("--p", (hi > lo ? (Math.min(hi, Math.max(lo, v)) - lo) / (hi - lo) * 100 : 0) + "%");
    if (this.o && this.o.textContent !== String(v)) this.o.textContent = v;
  }
  sync() {
    for (const k of ["min", "max", "step", "aria-label"]) if (this.hasAttribute(k)) this.attr(k, this.getAttribute(k), this.i);
    const v = +(this.bound ? this.value : this.v);
    if (Number.isFinite(v) && document.activeElement !== this.i) this.i.value = v;
    this.paint(+this.i.value);
  }
});
