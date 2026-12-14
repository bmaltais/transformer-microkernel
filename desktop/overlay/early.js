// Runs before the page module (so a file, not an inline script): the colour scheme, and window.KW, where errors of the page are collected.
(() => {
	const KW = window.KW = { t0: Date.now(), errors: [], ui: null, started: false };
	const root = document.documentElement;
	try {
		if (!localStorage.getItem("kw.theme")) localStorage.setItem("kw.theme", "dark");      // dark until the person says otherwise: the wallpaper is dark
		const theme = localStorage.getItem("kw.theme") === "light" ? "light" : "dark";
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
		try { if (KW.onError) KW.onError(e); } catch {}      // the Terminal says it (the top bar's error button is hidden)
		return e;
	};
	addEventListener("error", (ev) => KW.report("exception", ev.message || "Script error", ev.error?.stack || "", !KW.started), true);
	addEventListener("unhandledrejection", (ev) => KW.report("rejection", "Unhandled promise rejection: " + (ev.reason?.message ?? String(ev.reason)), ev.reason?.stack ?? "", !KW.started));
})();
