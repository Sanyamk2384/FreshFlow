import { test } from "node:test";
import assert from "node:assert/strict";
import {
  actionableBatchFilter,
  batchStatusFilter,
  daysUntilExpiry,
  RECENTLY_EXPIRED_DAYS,
  startOfToday,
} from "../src/utils/batchStatus.js";

const today = startOfToday(new Date("2026-12-06T15:30:00Z"));

test("today is the start of the UTC day", () => {
  assert.equal(today.toISOString(), "2026-12-06T00:00:00.000Z");
});

test("days until expiry counts selling days left", () => {
  assert.equal(daysUntilExpiry("2026-12-07", today), 1); // today is the last day
  assert.equal(daysUntilExpiry("2026-12-06", today), 0); // expired today
  assert.equal(daysUntilExpiry("2026-12-05", today), -1);
});

test("status filters split stock by expiry", () => {
  assert.deepEqual(batchStatusFilter("onShelf", today), {
    quantityRemaining: { $gt: 0 },
    expirationDate: { $gt: today },
  });
  assert.deepEqual(batchStatusFilter("expired", today), {
    quantityRemaining: { $gt: 0 },
    expirationDate: { $lte: today },
  });
  assert.deepEqual(batchStatusFilter("soldOut", today), { quantityRemaining: { $lte: 0 } });
  assert.deepEqual(batchStatusFilter("all", today), {});
});

test("risk report keeps only recently expired batches", () => {
  const filter = actionableBatchFilter(today);
  assert.equal(
    daysUntilExpiry(filter.expirationDate.$gte, today),
    -RECENTLY_EXPIRED_DAYS,
  );
});
