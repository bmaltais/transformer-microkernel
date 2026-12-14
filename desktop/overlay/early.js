// Runs before the page module (so a file, not an inline script): the colour scheme, and window.KW, where errors of the page are collected.
(() => {
	const KW = window.KW = { t0: Date.now(), errors: [], ui: null, started: false };
	const root = document.documentElement;
	try {
		const p = localStorage.getItem("kw.theme");
		const theme = p === "light" || (p !== "dark" && matchMedia("(prefers-color-scheme: light)").matches) ? "light" : "dark";
		root.setAttribute("data-theme", theme);
		root.setAttribute("data-desktop", "tmk");
		root.setAttribute("data-term-theme", theme);
		root.setAttribute("data-term-glass", "on");
	} catch {}
	KW.early = () => {};
	KW.report = (kind, message, detail, fatal) => {
		const e = { t: Date.now() - KW.t0, kind, message: String(message), detail: detail ? String(detail) : "", fatal: !!fatal };
		KW.errors.push(e);
		try { if (KW.ui) KW.ui.onError(e); } catch {}
		return e;
	};
	addEventListener("error", (ev) => KW.report("exception", ev.message || "Script error", ev.error?.stack || "", !KW.started), true);
	addEventListener("unhandledrejection", (ev) => KW.report("rejection", "Unhandled promise rejection: " + (ev.reason?.message ?? String(ev.reason)), ev.reason?.stack ?? "", !KW.started));
})();
