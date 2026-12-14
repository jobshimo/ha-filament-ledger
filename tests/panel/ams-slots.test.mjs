import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { aSpool, panelWith } from "./harness.mjs";

// A unit draws the trays the printer says it has (v2.10). Until then every unit was drawn
// with four, which hid trays 5–7 of the P3C's AMS 3P and 5–9 of the H3C's.
function amsUnit(state, ams = 1) {
  const panel = panelWith(state);
  return panel.amsUnitBlock("P3C1", ams, false);
}

function slotHeadings(html) {
  return [...html.matchAll(/data-slot="(\d+)"/g)].map((match) => Number(match[1]));
}

function machine(amsSlots) {
  return {
    _printer: { machines: [{ printer: "P3C1", ams_units: [1], ams_slots: amsSlots, trays: [] }] },
    _spools: [],
  };
}

describe("how many trays a unit is drawn with", () => {
  it("draws the seven trays of a P3C's AMS 3P", () => {
    assert.deepEqual(slotHeadings(amsUnit(machine({ 1: 7 }))), [1, 2, 3, 4, 5, 6, 7]);
  });

  it("draws the nine trays of an H3C's unit", () => {
    assert.deepEqual(slotHeadings(amsUnit(machine({ 1: 9 }))), [1, 2, 3, 4, 5, 6, 7, 8, 9]);
  });

  it("draws the one tray of an AMS HT", () => {
    assert.deepEqual(slotHeadings(amsUnit(machine({ 1: 1 }))), [1]);
  });

  it("falls back to four when the printer has not sized the unit", () => {
    assert.deepEqual(slotHeadings(amsUnit(machine({}))), [1, 2, 3, 4]);
    assert.deepEqual(slotHeadings(amsUnit({ _printer: null, _spools: [] })), [1, 2, 3, 4]);
  });

  it("still shows a spool the ledger holds in tray 7 before any snapshot", () => {
    const spool = aSpool({
      location: { kind: "AMS_SLOT", printer: "P3C1", ams: 1, slot: 7, label: "Tray 7" },
    });
    const html = amsUnit({ _printer: null, _spools: [spool] });
    assert.deepEqual(slotHeadings(html), [1, 2, 3, 4, 5, 6]);
    assert.match(html, /Galaxy Black/);
  });
});
