/* The UI schema's conformance check: in every page and state, each element the page draws is one the schema
   names (dashboards/explorer/ui/schema.json), no visible text sits outside a named element, no visible text
   holds a word the model does not have (run, single run, sitting), and nothing throws. `session` is not one
   of them: the interval the class reads is estimated per session unit, so the pages print a side's sessions.

   usage: node tests/schema_ui.js <base url> <shots dir> <states json> <schema json>
   The states file is [{name, page, url, do: [<action>], hash, net404}]; the actions are the ones NEXT below,
   and `hash` is the hash an action sets. A state with `net404` is one whose result file the site does not serve,
   so the browser's own 404 is not an error there.
   Writes a
   screenshot per state and prints a JSON report; exit 1 when a state breaks the schema. Used by
   tests/test_explorer_ui.py. */
"use strict";
const fs = require("fs");
const path = require("path");
/* playwright-core from PLAYWRIGHT_CORE when it is set, else wherever node's own module path finds it */
const { chromium } = require(process.env.PLAYWRIGHT_CORE || "playwright-core");

const [base, shots, statesFile, schemaFile] = process.argv.slice(2);
const states = JSON.parse(fs.readFileSync(statesFile, "utf8"));
const schema = JSON.parse(fs.readFileSync(schemaFile, "utf8"));
const names = Object.keys(schema.elements);
fs.mkdirSync(shots, { recursive: true });

/* every element the page draws, and every text node with ink in it that sits outside one; a hidden node shows
   nothing, so it is not stray */
function conformance(names) {
  const out = { unknown: [], stray: [], drawn: [], of: {}, banned: [] };
  const seen = new Set();
  document.querySelectorAll("[data-ui]").forEach((e) => {
    const n = e.getAttribute("data-ui");
    seen.add(n);
    if (!names.includes(n)) out.unknown.push(n);
    const of = e.getAttribute("data-ui-of");
    if (of) {
      out.of[n] = out.of[n] || [];
      if (out.of[n].length < 4 && !out.of[n].includes(of)) out.of[n].push(of);
    }
  });
  out.drawn = [...seen];
  const shown = (e) => {
    for (let x = e; x && x !== document.body; x = x.parentElement) {
      if (x.hidden || x.getAttribute("aria-hidden") === "true") return false;
    }
    return !!e.getClientRects().length;
  };
  /* the words the model does not have: a page that still says one of them has a view or a term left over */
  const BANNED = /\b(single\s+runs?|runs?|sittings?)\b/i;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let t = w.nextNode(); t; t = w.nextNode()) {
    if (!/\S/.test(t.nodeValue)) continue;
    const p = t.parentElement;
    if (!p || p.tagName === "SCRIPT" || p.tagName === "STYLE") continue;
    if (!shown(p)) continue;
    if (!p.closest("[data-ui]")) out.stray.push(t.nodeValue.trim().slice(0, 60));
    /* A value a publisher recorded is printed verbatim, always in the mono font (a pre, a code or .mono):
       the ban is on the pages' OWN words, not on a config key or a rerun command the data carries. */
    if (p.closest(".mono, pre, code")) continue;
    const m = BANNED.exec(t.nodeValue);
    if (m && out.banned.length < 8) out.banned.push(`${m[0]}: ${t.nodeValue.trim().slice(0, 60)}`);
  }
  return out;
}

/* Each action opens a state the first load does not reach. One that finds nothing to open says so, and the state
   reports it as `off` instead of failing: a run with no config to compare has no fold to open. */
const open = async (p, sel) => {
  const d = await p.$(`${sel} > summary`);
  if (!d) return `nothing matches ${sel}`;
  await d.click();
  return null;
};
const ACTIONS = {
  // a picker's list of choices, and what it says when the words typed match nothing
  picker: async (p) => {
    const i = await p.$('[data-ui="Picker Input"]');
    if (!i) return "the page has no picker";
    await i.click();
    await p.waitForSelector('[data-ui="Picker Option"]', { timeout: 10000 });
    return null;
  },
  nomatch: async (p) => {
    const i = await p.$('[data-ui="Picker Input"]');
    if (!i) return "the page has no picker";
    await i.click();
    await i.type("zzqq");
    await p.waitForFunction(() => {
      const s = document.querySelector('[data-ui="Picker Status"]');
      return s && s.textContent.trim() === "No match";
    }, null, { timeout: 10000 });
    return null;
  },
  // the drawer of a rundef's declared fields: its binary, its host and its inputs
  fields: async (p) => {
    const b = await p.$('[data-ui="Declared Fields Button"]');
    if (!b) return "the page names no declared fields";
    await b.click();
    await p.waitForSelector('[data-ui="Declared Fields Table"]', { timeout: 10000 });
    return null;
  },
  // every rep of a result, with its time and the data set it came in
  reps: async (p) => open(p, '[data-ui="Reps Table"]'),
  // two rundefs of a cell picked, which is what opens Compare
  pick: async (p) => {
    const sel = '[data-ui="Rundefs Table"] input[type=checkbox]';
    if ((await p.$$(sel)).length < 2) return "the cell has under two rundefs to pick";
    /* the view redraws on a pick, so the second box is found again after the first click */
    for (const i of [0, 1]) {
      const boxes = await p.$$(sel);
      await boxes[i].click();
      await p.waitForTimeout(100);
    }
    await p.waitForFunction(() => {
      const b = document.querySelector('[data-ui="Compare Picks"]');
      return b && b.querySelector("a");
    }, null, { timeout: 10000 });
    return null;
  },
  // every series back on, after a state that opened with some of them off
  seriesall: async (p) => {
    const b = await p.$('[data-ui="Series All None"] button');
    if (!b) return "the page has no series picks";
    await b.click();
    return null;
  },
  // a time chart reads its values out at the second the arrow keys walk to
  chart: async (p) => {
    const box = await p.$('[data-ui="Time Chart"] rect.hit');
    if (!box) return "the page draws no time chart";
    await box.focus();
    await p.keyboard.press("ArrowRight");
    await p.waitForFunction(() => {
      const r = document.querySelector('[data-ui="Time Chart Readout"]');
      return r && r.textContent.trim().length > 1;
    }, null, { timeout: 10000 });
    return null;
  },
  // a point's own table, which only a hover or the focus shows
  tip: async (p) => {
    // the point's own target, which is where a reader aims; the group's box spans its whole whisker
    const pt = await p.$('[data-ui="Commits Graph"] g.pt circle.hit');
    if (!pt) return "the page draws no point";
    await pt.hover();
    await p.waitForFunction(() => {
      const t = document.querySelector('[data-ui="Point Tooltip"]');
      return t && !t.hidden;
    }, null, { timeout: 10000 });
    return null;
  },
  // The state's own `hash`, set the way a reader editing the address bar or going Back sets it. A hash whose
  // result file the site does not serve must leave the Load Error in place of the view.
  hashgone: async (p, st) => {
    if (!st.hash) return "the state names no hash";
    await p.evaluate((x) => { location.hash = x; }, st.hash);
    await p.waitForSelector('[data-ui="Load Error"]', { timeout: 10000 }).catch(() => null);
    return null;
  },
};

(async () => {
  const bad = [];
  const report = { states: [], drawn: [], of: {}, byPage: {} };
  const b = await chromium.launch({ headless: true });
  const p = await b.newPage({ viewport: { width: 1600, height: 1100 } });
  const errs = [];
  p.on("pageerror", (e) => errs.push(String(e)));
  p.on("console", (m) => {
    if (m.type() === "error") errs.push("console: " + m.text());
  });
  for (const st of states) {
    /* a state is its page's own load: two states of one page differ only in the fragment, which on its own is a
       same-document navigation that leaves the page the state before it drew */
    await p.goto("about:blank");
    await p.goto(base + "/" + st.url);
    /* the page has rendered when #out holds something and is no longer busy */
    await p
      .waitForFunction(
        () => {
          const o = document.getElementById("out");
          return !!o && o.children.length > 0 && !o.hasAttribute("aria-busy");
        },
        null,
        { timeout: 30000 }
      )
      .catch((e) => errs.push(st.name + ": the page never finished a render: " + String(e.message || e).split("\n")[0]));
    await p.waitForTimeout(200);
    const off = [];
    for (const a of st.do || []) {
      if (!ACTIONS[a]) {
        errs.push(`${st.name}: there is no action ${a}`);
        continue;
      }
      const why = await ACTIONS[a](p, st).catch((e) => {
        errs.push(`${st.name}: ${a}: ${String(e.message || e).split("\n")[0]}`);
        return null;
      });
      if (why) off.push(`${a}: ${why}`);
      await p.waitForTimeout(150);
    }
    /* a state that asks for a result file the site does not serve expects the browser's own 404 */
    const mine = st.net404 ? errs.filter((e) => !/Failed to load resource|404/.test(e)) : errs.slice();
    const c = await p.evaluate(conformance, names);
    await p.screenshot({ path: path.join(shots, `${st.name}.png`), fullPage: true });
    const wide = await p.evaluate(() => document.documentElement.scrollWidth > innerWidth + 2);
    const s = { state: st.name, page: st.page, errs: mine, unknown: c.unknown, stray: c.stray,
      elements: c.drawn.length, drawn: c.drawn, horizontal_scroll: wide };
    if (c.banned.length) s.banned = c.banned;
    if (off.length) s.off = off;
    report.states.push(s);
    for (const n of c.drawn) {
      if (!report.drawn.includes(n)) report.drawn.push(n);
      report.byPage[st.page] = report.byPage[st.page] || [];
      if (!report.byPage[st.page].includes(n)) report.byPage[st.page].push(n);
    }
    for (const [n, of] of Object.entries(c.of)) {
      report.of[n] = [...new Set([...(report.of[n] || []), ...of])].slice(0, 4);
    }
    if (mine.length || c.unknown.length || c.stray.length || c.banned.length) bad.push(s);
    errs.length = 0;
  }
  await p.close();
  await b.close();
  report.undrawn = names.filter((n) => !report.drawn.includes(n));
  console.log(JSON.stringify(report, null, 1));
  if (bad.length) {
    console.error(
      "the pages broke the schema in " +
        bad.map((s) => s.state).join(", ") +
        ": " +
        JSON.stringify(bad.map((s) => ({ state: s.state, errs: s.errs, unknown: s.unknown, stray: s.stray.slice(0, 5),
          banned: (s.banned || []).slice(0, 5) })))
    );
    process.exit(1);
  }
})();
