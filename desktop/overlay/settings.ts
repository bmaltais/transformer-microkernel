// What a person would later change by asking tmk (words, limits, names): all in this one file, so that it can come from tmk as data and
// no edit of their code holds any of it (design, decision 14). The rules about who may look like the Terminal are in bridge.ts.

/** The Terminal: tmk's own window. Its id has a hyphen after "tmk-os", which no app name can have (apps.py NAME: a-z, 0-9, _), so no app gets it. */
export const TERMINAL = { id: "tmk-os-terminal", window: "tmk-console", title: "Terminal", icon: "console", prompt: "tmk>", box: { w: 600, h: 400, x: 16, y: 16 } };

/** The colours of the tiles of tmk's apps, by their place in the list. */
export const PALETTE: [string, string][] = [["#4facff", "#1763f0"], ["#4ee07a", "#12a150"], ["#ffc04a", "#f5820b"], ["#ff7ab0", "#e0356f"], ["#4fdcec", "#0f9bc0"], ["#b794ff", "#7546e8"], ["#ff8d74", "#ee4130"]];
/** An app's name as tmk makes it (tmk/apps.py NAME). */
export const APP_NAME = /^[a-z][a-z0-9_]{0,15}$/;
export const appId = (name: string) => `tmk-${name}`;

/** Said first in the title of what web text shaped: the title bar cuts a long title at its end, so this stays. */
export const WEB_LABEL = "[web]";
export const DEFAULT_LEVEL = "low";      // the security level that gets no mark (tmk/security.py DEFAULT)
/** What tmk adds after the title of a test window of a brain's `use` (tmk/desktop.py TEST_TITLE). */
export const TEST_TITLE = " (test)";

export const LOG_MAX = 1000;        // lines the Terminal keeps
export const ASK_ARM_MS = 500;      // how long a question is on the Terminal before it counts as shown (the terminal's `ARM` waits as long)
export const SYNC_MS = 10000;       // the longest a snapshot may take
export const ATTACH_MAX = 8;        // pictures and files that go with one line
export const ATTACH_BYTES = 15 * 1024 * 1024;      // and the most they weigh together (tmk/composer.py MAX_ATTACH_TOTAL: the server's body cap holds them in base64 and a full line; tests/test_composer.py)
export const SCENE_MS = 100;        // how long the desktop is at rest before the page says how it looks (`desk_scene`; tmk/uifiles.py DESK_* hold the same limits)
export const SCENE_MAX = { windows: 40, dock: 40, errors: 5, text: 200, title: 120, tile: 80, font: 60 };      // the most of each that it holds, and the longest text
export const SHADOW_BLUR = { rest: 20, focus: 35 };      // the blur in px of one level of /etc/style shadow, for a window at rest and for the focused one (glass.css --wm-shadow, --wm-shadow-focus)
export const BAR_MS = 120;          // how long a typed text rests before the input bar is asked for a ghost

export const WORDS = {
	greeting: "tmk's desktop. ",
	licences: "Licences",
	licencesAfter: " of this page: MIT, and its packages.",
	noAccess: "No access: the token is not this tmk's any more. Open the address that tmk printed at start (in this tab, or a new one).",
	unreachable: "The server is not reachable.",
	asked: "tmk asks:",
	askOver: "That question is over.",
	nothingAsked: "Nothing is asked on this page, so there is nothing to approve here. A held list is shown in the Terminal when it comes.",
	answer: (label: string, text: string) => `${label}: type ${text}`,
	pageError: "This page had a problem: ",
	cancelled: "Cancelled.",
	unclean: (cause: string) => `The turn did not finish cleanly: ${cause || "nothing said why (the lines above are all there is)"}.`,
	attach: "Attach a picture or a file",
	removeFile: (name: string) => `Remove ${name}`,
	tooLong: (max: number, n: number) => `A text can be at most ${max.toLocaleString("en-US")} characters; this one has ${n.toLocaleString("en-US")}. Nothing was sent.`,
	tooMany: (max: number) => `At most ${max} attachments.`,
	tooBig: (name: string, max: number) => `${name} would take the attachments over ${max / 1024 / 1024} MB.`,
	unreadable: (name: string) => `Could not read ${name}.`,
	lineMark: "$",
	lineLabel: (title: string) => `Command line of ${title}`,
	undo: "Undo last change",
	removeApp: (title: string) => `Remove ${title}`,
	removed: (title: string) => `Removed ${title}. Undo last change brings it back.`,
	working: "working…",
	fetched: (cmd: string, lines: number, chars: number) => `${cmd} · ${lines} lines · ${chars} characters (click to show)`,
	workingPlaceholder: "working… (Stop or Ctrl+C cancels)",
	badApp: "An app with a name that tmk does not make was left out of the list.",
};
