/**
 * Tests for the graphing calculator's axis and viewport formatting
 * (issue #1511). The helpers ship as a classic script because the calculator
 * page keeps inline handlers, so they are loaded here the way the browser
 * loads them: evaluated against a fake window.
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../public/js/graph-format.js", import.meta.url), "utf8");

function loadFormat() {
  const sandbox = { window: {} };
  vm.runInNewContext(source, sandbox);
  return sandbox.window.GraphFormat;
}

const GraphFormat = loadFormat();

/** The calculator's own tick-step choice, repeated so the tests use real steps. */
function niceStep(range, maxTicks, gridSizeMul = 1) {
  const raw = range / maxTicks;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const r = raw / mag;
  const step = r < 1.5 ? 1 : r < 3.5 ? 2 : r < 7.5 ? 5 : 10;
  return step * mag * gridSizeMul;
}

test("decimal precision follows the grid step", () => {
  assert.equal(GraphFormat.decimalsForStep(1), 0);
  assert.equal(GraphFormat.decimalsForStep(2), 0);
  assert.equal(GraphFormat.decimalsForStep(0.5), 1);
  assert.equal(GraphFormat.decimalsForStep(0.05), 2);
  assert.equal(GraphFormat.decimalsForStep(0.000005), 6);
  assert.equal(GraphFormat.decimalsForStep(0.0000002), 7);
  assert.equal(GraphFormat.decimalsForStep(0.00000000000000000001), GraphFormat.MAX_DECIMALS);
});

test("a step of zero, a negative step or a non-number falls back to no decimals", () => {
  assert.equal(GraphFormat.decimalsForStep(0), 0);
  assert.equal(GraphFormat.decimalsForStep(-0.5), 0);
  assert.equal(GraphFormat.decimalsForStep(Number.NaN), 0);
  assert.equal(GraphFormat.decimalsForStep(undefined), 0);
});

test("the viewport readout uses the span, with two guard digits", () => {
  assert.equal(GraphFormat.decimalsForSpan(20), 1);
  assert.equal(GraphFormat.decimalsForSpan(1), 2);
  assert.equal(GraphFormat.decimalsForSpan(0.00004), 7);
  assert.equal(GraphFormat.decimalsForSpan(0), 3);
  assert.equal(GraphFormat.decimalsForSpan(-1), 3);
});

test("labels one grid step apart never print the same value at deep zoom", () => {
  // The reproduction in #1511: zoomed in around x = 3.6.
  const xMin = 3.599980352836591;
  const xMax = 3.6000196471634074;
  const step = niceStep(xMax - xMin, 10);
  assert.ok(Math.abs(step - 0.000005) < 1e-12, `unexpected step ${step}`);

  const labels = [];
  const first = Math.ceil(xMin / step) * step;
  for (let x = first; x <= xMax + step * 0.01; x += step) {
    labels.push(GraphFormat.formatAxisLabel(x, step));
  }

  assert.ok(labels.length >= 5, `expected several labels, got ${labels.join(",")}`);
  assert.equal(new Set(labels).size, labels.length, `labels collapsed: ${labels.join(",")}`);
  assert.ok(!labels.every((label) => label === "3.6"));
  assert.ok(labels.includes("3.599985"));
  assert.ok(labels.includes("3.600000"));
});

test("labels stay distinct across a range of zoom levels", () => {
  for (let zoom = 0; zoom <= 40; zoom += 1) {
    const span = 20 * Math.pow(0.72, zoom);
    const step = niceStep(span, 10);
    const center = 3.6;
    const xMin = center - span / 2;
    const labels = [];
    const first = Math.ceil(xMin / step) * step;
    for (let x = first; x <= center + span / 2 + step * 0.01; x += step) {
      labels.push(GraphFormat.formatAxisLabel(x, step));
    }
    assert.equal(new Set(labels).size, labels.length, `zoom ${zoom} collapsed: ${labels.join(",")}`);
  }
});

test("the viewport readout never shows an identical minimum and maximum", () => {
  const [low, high] = GraphFormat.formatRange(3.599980352836591, 3.6000196471634074);
  assert.notEqual(low, high);
  assert.equal(low, "3.5999804");
  assert.equal(high, "3.6000196");
});

test("the viewport readout keeps a sane precision for ordinary ranges", () => {
  assert.equal(GraphFormat.formatRange(0, 20).join("|"), "0.0|20.0");
  assert.equal(GraphFormat.formatRange(-1.5, 1.5).join("|"), "-1.50|1.50");
});

test("equal or non-finite bounds do not throw or produce NaN", () => {
  const [low, high] = GraphFormat.formatRange(2, 2);
  assert.equal(Number.isNaN(Number(low)), false);
  assert.equal(Number.isNaN(Number(high)), false);
  assert.equal(GraphFormat.formatRange(Number.NaN, 1).join("|"), "|");
  assert.equal(GraphFormat.formatRange(0, Infinity).join("|"), "|");
});

test("negative zero prints as zero", () => {
  assert.equal(GraphFormat.formatAxisLabel(-0, 1), "0");
  assert.equal(GraphFormat.formatAxisLabel(-0.0000000001, 0.0000000001), "-0.0000000001");
  assert.equal(GraphFormat.formatAxisLabel(0, 0.000005), "0.000000");
});

test("labels keep their precision past the fixed-point limit", () => {
  // CodeRabbit's finding: after ~95 zoom-ins the span is about 5.6e-13, the
  // required decimals exceed the cap, and fixed-point printed every tick as 0.
  const step = 1e-13;
  const labels = [2.5e-13, 3.5e-13, 4.5e-13].map((value) => GraphFormat.formatAxisLabel(value, step));
  assert.equal(new Set(labels).size, labels.length, `labels collapsed: ${labels.join(",")}`);
  assert.ok(labels.every((label) => label !== "0.000000000000"), labels.join(","));
});

test("the viewport readout stays readable past the fixed-point limit", () => {
  const [low, high] = GraphFormat.formatRange(-2.796e-13, 2.796e-13);
  assert.notEqual(low, high);
  assert.notEqual(low, "0.000000000000");
  assert.match(low, /e-13$/);
  assert.match(high, /e-13$/);
});

test("exponential labels keep the precision the grid step asks for", () => {
  // CodeRabbit's finding: a fixed two-digit mantissa printed all three of
  // these ticks as "1.00e+3".
  const step = 5e-10;
  const labels = [1000, 1000 + step, 1000 + 2 * step].map((value) =>
    GraphFormat.formatAxisLabel(value, step),
  );
  assert.equal(new Set(labels).size, labels.length, `labels collapsed: ${labels.join(",")}`);
  assert.ok(labels[0].startsWith("1.000000000000"), labels.join(","));
});

test("very large values fall back to exponential form instead of a long label", () => {
  const label = GraphFormat.formatAxisLabel(1000000000000000, 100000000000000);
  assert.match(label, /e\+/);
  assert.ok(label.length <= 14, `label too long: ${label}`);
});

test("non-finite axis values print nothing rather than NaN", () => {
  assert.equal(GraphFormat.formatAxisLabel(Number.NaN, 1), "");
  assert.equal(GraphFormat.formatAxisLabel(Infinity, 1), "");
});
