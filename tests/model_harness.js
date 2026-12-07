// Runs the model's own JS (dashboards/explorer/web/model.js) in node, with no DOM, and prints what one of its
// functions returns as JSON. tests/test_model.py uses it to hold model.js and model.py to the same results.
// usage: node model_harness.js '<{"call": <name>, "args": [...]} JSON>'
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const WEB = path.join(__dirname, "..", "dashboards", "explorer", "web");
const ctx = vm.createContext({ console, TextEncoder, DataView, Uint8Array, Uint32Array });
vm.runInContext(fs.readFileSync(path.join(WEB, "model.js"), "utf8"), ctx, { filename: "model.js" });

const { call, args } = JSON.parse(process.argv[2]);
const out = vm.runInContext(`${call}(...__args)`, Object.assign(ctx, { __args: args }));
process.stdout.write(JSON.stringify(out === undefined ? null : out));
