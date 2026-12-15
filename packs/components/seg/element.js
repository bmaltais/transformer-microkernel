// <tmk-seg bind="x"> of <button value="a">: a click, or an arrow key on the chosen button, stores its value in the declared state x (or calls call="h" with {value}).
tmk.define("seg", class extends tmk.Element {
  init() {
    this.addEventListener("click", e => { const b = e.target.closest("button"); if (b && this.contains(b)) this.put(this.val(b)); });
    this.addEventListener("keydown", e => {
      const all = this.items(), at = all.indexOf(document.activeElement), to = { ArrowRight: at + 1, ArrowDown: at + 1, ArrowLeft: at - 1, ArrowUp: at - 1, Home: 0, End: all.length - 1 }[e.key];
      if (at < 0 || to === undefined || !all.length) return;
      e.preventDefault();
      const b = all[(to + all.length) % all.length];
      b.focus();
      this.put(this.val(b));
    });
  }
  items() { return [...this.querySelectorAll("button")]; }
  val(b) { return b.getAttribute("value") ?? b.textContent.trim(); }
  sync() {
    this.attr("role", "group");
    const all = this.items(), v = String(this.bound ? this.value ?? "" : this.v ?? ""), on = all.find(b => this.val(b) === v) || all[0];
    for (const b of all) { this.attr("aria-pressed", String(b === on && this.val(b) === v), b); b.tabIndex = b === on ? 0 : -1; }
  }
});
