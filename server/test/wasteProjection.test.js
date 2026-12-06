import { test } from "node:test";
import assert from "node:assert/strict";
import { bestAction, findDiscount, projectBatches, riskFromUnsold } from "../src/utils/wasteProjection.js";

const flat = (perDay) => () => perDay;

test("forecast demand sells batches in order and the rest is left at expiry", () => {
  // 10/day. Older batch: 25 left, 2 selling days. Newer: 40 left, 5 selling days.
  const batches = [
    { receivedDay: -3, expiryDay: 2, remaining: 25 },
    { receivedDay: -1, expiryDay: 5, remaining: 40 },
  ];
  const [older, newer] = projectBatches(batches, flat(10));
  assert.equal(older.unsold, 5); // sells 20 in 2 days
  assert.equal(older.sellOutDay, null);
  // Day 0-1 demand went to the older batch, days 2-4 to this one: 30 of 40.
  assert.equal(newer.unsold, 10);
});

test("a batch that arrives later only sells from its received day", () => {
  const [batch] = projectBatches([{ receivedDay: 3, expiryDay: 5, remaining: 15 }], flat(10));
  assert.equal(batch.unsold, 0);
  assert.equal(batch.sellOutDay, 4);
});

test("weighed quantities keep decimals", () => {
  const [batch] = projectBatches([{ receivedDay: 0, expiryDay: 3, remaining: 4.5 }], flat(1.25));
  assert.equal(batch.unsold, 0.75);
});

test("the smallest discount whose lift sells the batch out is chosen", () => {
  const batches = [{ receivedDay: 0, expiryDay: 4, remaining: 50 }]; // 40 sells at 10/day
  const lifts = [
    { discount: 10, multiplier: 1.1 },
    { discount: 20, multiplier: 1.3 },
    { discount: 30, multiplier: 1.6 },
  ];
  assert.deepEqual(findDiscount(batches, 0, flat(10), lifts, "pcs"), { discount: 20, unsoldAfter: 0 });
  const tooMuch = [{ receivedDay: 0, expiryDay: 2, remaining: 100 }];
  assert.deepEqual(findDiscount(tooMuch, 0, flat(10), lifts, "pcs"), { discount: 30, unsoldAfter: 68 });
});

test("risk follows the share expected to be left over", () => {
  assert.equal(riskFromUnsold(0.4, 100, "pcs"), "LOW");
  assert.equal(riskFromUnsold(10, 100, "pcs"), "MODERATE");
  assert.equal(riskFromUnsold(20, 100, "pcs"), "HIGH");
  assert.equal(riskFromUnsold(50, 100, "pcs"), "CRITICAL");
  assert.equal(riskFromUnsold(0.04, 1, "kg"), "LOW");
});

test("a short-dated batch behind older stock is sold first before any discount", () => {
  // Older batch lasts 30 days; the newer one expires in 3 and would never be reached.
  const batches = [
    { receivedDay: -5, expiryDay: 30, remaining: 100 },
    { receivedDay: -1, expiryDay: 3, remaining: 20 },
  ];
  assert.equal(projectBatches(batches, flat(10))[1].unsold, 20);
  const lifts = [{ discount: 10, multiplier: 1.1 }];
  assert.deepEqual(bestAction(batches, 1, flat(10), lifts, "pcs"), { rotate: true, discount: 0, unsoldAfter: 0 });
});
