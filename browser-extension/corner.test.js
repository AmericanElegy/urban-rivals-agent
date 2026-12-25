import { webcrypto } from "node:crypto";
globalThis.crypto ??= webcrypto;
import test from "node:test";
import assert from "node:assert/strict";

// Between frames the Advisor looks at the top left corner on the opponent's
// time, never faster than Chrome allows, and never at another tab.
test("the corner is watched on the opponent's turn only, within Chrome's two captures a second", async () => {
  let listener;
  let shownTab = true;
  let answer = "Waiting for a readable YOUR TURN board";
  const url = "https://www.urban-rivals.com/game/play/webgl/";
  const tab = { id: 7, windowId: 9, active: true, url };
  const g = { x: 100, y: 50, width: 1000, height: 562, viewportWidth: 1600, viewportHeight: 900 };
  const shots = [];
  const frames = [];
  const cuts = [];
  globalThis.createImageBitmap = async () => ({ width: 3200, height: 1800, close() {} });
  globalThis.OffscreenCanvas = class {
    getContext() { return { drawImage: (image, ...box) => cuts.push(box) }; }
    async convertToBlob() { return new Blob(["corner"]); }
  };
  globalThis.chrome = {
    tabs: {
      query: async () => [tab],
      get: async () => ({ ...tab, active: shownTab }),
      captureVisibleTab: async (windowId, { format }) => { shots.push([Date.now(), format]); return `data:image/${format};base64,cGl4ZWxz`; },
    },
    windows: { get: async () => ({ focused: true }) },
    scripting: { executeScript: async () => [{ result: shownTab ? g : null }] },
    debugger: { attach: async () => { throw new Error("Advisor must not attach input"); }, onDetach: { addListener: () => {} } },
    runtime: { getURL: (path) => "chrome-extension://test/" + path, onMessage: { addListener: (handler) => { listener = handler; } } },
  };
  globalThis.fetch = async (endpoint, options) => {
    if (endpoint.endsWith("/ready")) return { ok: true, json: async () => ({ execute_enabled: false }) };
    const body = JSON.parse(options.body);
    if (endpoint.endsWith("/stop")) return { ok: true };
    frames.push(body);
    await new Promise((resolve) => setTimeout(resolve, 1200));     // the bridge reads the frame
    return { ok: true, json: async () => ({ status: answer, action: null, sequence: body.sequence, run_id: body.run_id }) };
  };
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const popup = { url: "chrome-extension://test/popup.html" };
  await import("./worker.js?corner-test");
  await new Promise((resolve) => listener({ type: "start", token: "x".repeat(43), execute: false, advisor: true, mode: "efc" }, popup, resolve));
  try {
    await wait(5500);
    const gaps = shots.slice(1).map(([t], i) => t - shots[i][0]);
    assert.ok(Math.min(...gaps) >= 500, `captures too close: ${gaps}`);
    const looks = frames.flatMap((f) => (f.corners ?? []).map((c) => c.t).concat(f.captured_at));
    assert.ok(looks.length >= 6, `only ${looks.length} looks`);
    assert.deepEqual(looks, [...looks].sort((a, b) => a - b));
    const steady = looks.slice(2).map((t, i) => t - looks[i + 1]);
    assert.ok(Math.max(...steady) < 0.75, `looks too far apart: ${steady}`);
    assert.equal(frames.find((f) => f.corners).corners[0].jpg, btoa("corner"));
    // 1 and 11% into the canvas, at the capture's own scale (2 to 1).
    assert.deepEqual(cuts[0].map(Math.round), [220, 224, 150, 146, 0, 0, 64, 64]);

    answer = "Advisor: [EFC] Fowl (3★) with 0 Pillz";                 // the user's own turn
    await wait(1600);
    const jpegs = () => shots.filter(([, format]) => format === "jpeg").length;
    const before = jpegs();
    await wait(1500);
    assert.equal(jpegs(), before);
  } finally {
    await new Promise((resolve) => listener({ type: "stop" }, popup, resolve));
  }
  const after = shots.length;
  await wait(700);
  assert.equal(shots.length, after);
});
