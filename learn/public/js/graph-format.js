/**
 * Axis and viewport number formatting for the graphing calculator
 * (learn/public/calculator.html, issue #1511).
 *
 * The calculator used a fixed number of significant digits for tick labels and
 * for the viewport readout. Once the visible span gets smaller than that
 * precision, neighbouring grid lines print the same value and the readout shows
 * a range like "[3.6, 3.6]", which is useless when a learner is zooming in to
 * find a root or an intersection.
 *
 * These helpers derive the decimal precision from the current grid interval, so
 * consecutive labels stay distinguishable at any zoom level. They are a plain
 * classic script (the page's inline script uses inline handlers and cannot
 * become a module), exposed as `window.GraphFormat` and unit-tested from
 * `learn/tests/test_graph_format.mjs`.
 */
(function (global) {
  "use strict";

  var MAX_DECIMALS = 12;
  var MAX_LABEL_CHARS = 14;

  function clamp(value, low, high) {
    return Math.min(high, Math.max(low, value));
  }

  /**
   * Decimal places needed so that two coordinates one `step` apart print as
   * different strings. A step of 5e-6 needs 6 decimals; a step of 1 needs none.
   */
  function decimalsForStep(step) {
    if (!Number.isFinite(step) || step <= 0) return 0;
    return clamp(Math.ceil(-Math.log10(step)), 0, MAX_DECIMALS);
  }

  /** Decimal places for the viewport readout: the span plus two guard digits. */
  function decimalsForSpan(span) {
    if (!Number.isFinite(span) || span <= 0) return 3;
    return clamp(Math.ceil(-Math.log10(span)) + 2, 0, MAX_DECIMALS);
  }

  function stripNegativeZero(text) {
    return /^-0(?:\.0+)?$/.test(text) ? text.slice(1) : text;
  }

  /** Format one tick label at a precision derived from the grid step. */
  function formatAxisLabel(value, step) {
    if (!Number.isFinite(value)) return "";
    var text = stripNegativeZero(value.toFixed(decimalsForStep(step)));
    if (text.length > MAX_LABEL_CHARS) {
      var exponential = value.toExponential(2);
      if (exponential.length < text.length) text = exponential;
    }
    return text;
  }

  /** Format the two ends of the visible range, never collapsing them into one value. */
  function formatRange(min, max) {
    if (!Number.isFinite(min) || !Number.isFinite(max)) return ["", ""];
    var decimals = decimalsForSpan(Math.abs(max - min));
    var low = stripNegativeZero(min.toFixed(decimals));
    var high = stripNegativeZero(max.toFixed(decimals));
    while (low === high && decimals < MAX_DECIMALS) {
      decimals += 1;
      low = stripNegativeZero(min.toFixed(decimals));
      high = stripNegativeZero(max.toFixed(decimals));
    }
    return [low, high];
  }

  global.GraphFormat = {
    MAX_DECIMALS: MAX_DECIMALS,
    decimalsForStep: decimalsForStep,
    decimalsForSpan: decimalsForSpan,
    formatAxisLabel: formatAxisLabel,
    formatRange: formatRange,
  };
})(typeof window !== "undefined" ? window : globalThis);
