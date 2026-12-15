// The old page's way to the block renderer (blocks.js, a module): its names become globals for app.js and desktop.js, which are plain scripts.
// A module script runs in document order with the deferred ones, so this comes first in index.html.
import * as blocks from "/blocks.js";

const { setHost, ...names } = blocks;
Object.assign(globalThis, names);
setHost({ api: (...a) => api(...a), note: (...a) => note(...a) });      // app.js's own, looked up when they are called
