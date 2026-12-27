import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

function element() {
  return { style: {}, innerHTML: "", children: [], textContent: "",
    replaceChildren(...nodes) { this.innerHTML = ""; this.children = nodes; } };
}

test("a warning takes the place of older advice, and advice names its round", async () => {
  const byId = {};
  const window = { innerWidth: 1900 };
  const document = {
    getElementById: (id) => byId[id] ?? null,
    createElement: element,
    body: { appendChild: (node) => { byId[node.id] = node; } },
  };
  new Function("window", "document", await readFile(new URL("./overlay.js", import.meta.url), "utf8"))(window, document);
  const hud = () => byId["ur-agent-advisor-hud"];
  window.__urAgentOverlay.showRecommendation({ card_name: "C-Ortez", stars: 5, power: 8, damage: 8, pillz: 0, win_prob: .86, mode: "efc", round: 2 });
  assert.match(hud().innerHTML, /EFC · ROUND 2/);
  assert.match(hud().innerHTML, /C-Ortez/);
  window.__urAgentOverlay.showWarning("Can't read round 3");
  assert.doesNotMatch(hud().innerHTML, /C-Ortez/);
  assert.equal(hud().children[0].textContent, "⚠ Can't read round 3");
  window.__urAgentOverlay.showRecommendation({ card_name: "Jean", stars: 2, power: 8, damage: 1, pillz: 0, win_prob: 1, mode: "efc", round: 3 });
  assert.match(hud().innerHTML, /ROUND 3[\s\S]*Jean/);
  assert.match(hud().innerHTML, /Match 100%/);
  assert.doesNotMatch(hud().innerHTML, /FURY|Seen before/);
  window.__urAgentOverlay.showRecommendation({ card_name: "C-Ortez", stars: 5, power: 8, damage: 8, pillz: 0, win_prob: .78, mode: "efc", round: 2, outlook: "expect to lose it, saving pillz" });
  assert.match(hud().innerHTML, /Match 78% · Round: expect to lose it, saving pillz/);
  window.__urAgentOverlay.showRecommendation({ card_name: "Jean", stars: 2, power: 8, damage: 1, pillz: 0, win_prob: 1, mode: "efc", round: 1,
    rival: { name: "<img src=x>", lines: ["Met 2 times before: you won 1, lost 1", "<img src=x>: bet 4 last time", "Round 1, leading: bet 2 last time"] } });
  assert.match(hud().innerHTML, /Seen before: &#60;img src=x&#62;: bet 4 last time/);
  assert.doesNotMatch(hud().innerHTML, /<img|Met 2|leading/);
  window.__urAgentOverlay.showRecommendation({ card_name: "Jean", stars: 2, power: 8, damage: 1, pillz: 3, fury: true, win_prob: 1, mode: "efc", round: 1,
    rival: { name: "Someone", lines: ["Met 1 time before: you won 1, lost 0", "397 rounds seen in their videos"] } });
  assert.match(hud().innerHTML, /3 pillz <span[^>]*>\+ FURY/);
  assert.doesNotMatch(hud().innerHTML, /Seen before/);
});
