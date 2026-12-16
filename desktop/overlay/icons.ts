// The pictures of the apps (a 16 x 16 path each, by the icon name that an app's definition gives); one list, here.
const icons: Record<string, string> = {
	console: "M2 3h12v10H2z M4.5 6.5l2 1.5-2 1.5 M8 10.5h3.5", canvas: "M2 3h12v10H2z M5 10.5V8 M8 10.5V5.5 M11 10.5V8.5",
	calc: "M3.5 2h9v12h-9z M5.5 4.5h5v2h-5z M5.5 9.5h.01 M8 9.5h.01 M10.5 9.5h.01 M5.5 12h.01 M8 12h.01 M10.5 12h.01",
	monitor: "M1.5 8.5h3l1.5-5 3 9 1.5-4h4", chart: "M2 13.5h12 M4.5 11V8 M8 11V3.5 M11.5 11V6.5",
	shield: "M8 1.5l5 2v4c0 3.2-2 5.2-5 7-3-1.8-5-3.8-5-7v-4z M5.8 8l1.7 1.7 3-3.4",
	apps: "M2.5 2.5h4.5v4.5H2.5z M9 2.5h4.5v4.5H9z M2.5 9h4.5v4.5H2.5z M9 9h4.5v4.5H9z",
	look: "M2 4.5h7 M12 4.5h2 M2 8h2 M7 8h7 M2 11.5h8 M13 11.5h1 M10.5 3v3 M5.5 6.5v3 M11.5 10v3",
	min: "M3.5 8h9", max: "M3.5 3.5h9v9h-9z", restore: "M5.5 5.5h7v7h-7z M3.5 10.5v-7h7", close: "M4 4l8 8 M12 4l-8 8",
};
export default icons;
