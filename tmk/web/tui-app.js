(() => {
	const frame = document.querySelector("iframe");
	const error = document.querySelector("#error");
	const token = new URLSearchParams(location.hash.slice(1)).get("token") || "";
	const id = location.pathname.slice("/tui/".length);
	history.replaceState(null, "", location.pathname);

	window.addEventListener("message", async (event) => {
		if (!frame || event.source !== frame.contentWindow || event.origin !== "null") return;
		const call = event.data;
		if (!call || call.tmk !== "call" || typeof call.name !== "string" || !call.name.length || call.name.length > 24) return;
		const values = call.values && typeof call.values === "object" && !Array.isArray(call.values) ? call.values : {};
		try {
			const response = await fetch("/api/tui_event", {
				method: "POST",
				headers: { "Content-Type": "application/json", "X-TMK-Token": token },
				body: JSON.stringify({ frame: id, name: call.name, values }),
			});
			if (!response.ok) {
				const body = await response.json().catch(() => ({}));
				error.textContent = body.error || `The request failed (${response.status}).`;
				error.hidden = false;
			}
		} catch {
			error.textContent = "The mini-app could not reach tmk-os.";
			error.hidden = false;
		}
	});
})();
