// <tmk-switch bind="x">: a click, Space or Enter flips the declared state x (or calls the handler of call="h" with {value}); aria-checked tells the look and the readers.
tmk.define("switch", class extends tmk.Element {
  init() {
    this.addEventListener("click", () => this.flip());
    this.addEventListener("keydown", e => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); this.flip(); } });
  }
  flip() { if (!this.hasAttribute("disabled")) this.put(!this.on); }
  get on() { return this.bound ? !!this.value : !!this.v; }
  sync() { this.attr("role", "switch"); this.attr("tabindex", "0"); this.attr("aria-checked", String(this.on)); }
});
