// Demo data generator for FreshFlow: several store owners, each with their own
// stores, products, habits and data problems (see personas.mjs and PATTERNS.md).
// Not part of the app. Run it manually, and again on presentation day so fresh
// food lines up with the date you present:
//
//   node sample-data/generate.mjs                        # every owner, data ending today
//   node sample-data/generate.mjs --persona bulk-buyer   # one owner
//   node sample-data/generate.mjs --end 2027-01-15       # data ending on that date
//   node sample-data/generate.mjs --seed 7               # other randomness
//
// For every day it simulates customer demand (weekday, season, weather, festivals,
// discounts with a hidden per-product elasticity, growth), the owner re-ordering
// in their own style, deliveries with real expiry dates, markdowns, price tests or
// promotions, missed deliveries (stockouts) and stock that expires unsold (waste).
//
// Output per owner, in sample-data/users/<id>/ (upload in this order, or use
// server/scripts/load-sample.mjs):
//   stores.csv, products.csv, inventory/*.csv, sales/sales-YYYY-MM.csv
//   truth.json.gz  - what really drove the data (elasticities, true daily demand,
//                    waste). Never uploaded; used by AIModel/replay.py to check the
//                    system against the truth.
// Inventory rows are written as received (quantity_current = quantity_received);
// uploading the sales files then takes stock from the right batches, exactly the
// way the server does, so what is left afterwards is the true current stock.

import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";
import { fileURLToPath } from "node:url";
import { CATALOG, SEASONS, DEPARTMENT_OF } from "./catalog.mjs";
import { PERSONAS, ELASTICITY, STOCKPILE } from "./personas.mjs";

const dir = path.dirname(fileURLToPath(import.meta.url));
const festivalsFile = path.join(dir, "..", "AIModel", "app", "festivals.json");

// ---------------------------------------------------------------- arguments
const args = Object.fromEntries(
  process.argv
    .slice(2)
    .join(" ")
    .split("--")
    .filter(Boolean)
    .map((part) => part.trim().split(/\s+/))
    .map(([key, value]) => [key, value]),
);
const DAY = 86_400_000;
const todayLocal = () => {
  const now = new Date();
  return Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
};
const END = args.end ? Date.parse(`${args.end}T00:00:00Z`) : todayLocal();
if (Number.isNaN(END)) throw new Error(`--end must look like 2027-01-15, got "${args.end}"`);
const SEED = Number(args.seed || 42);
const ONLY = args.persona || null;
const INVENTORY_ROWS_PER_FILE = 12_000; // keeps each file well under Vercel's 4.5 MB upload cap

if (ONLY && !PERSONAS.some((p) => p.id === ONLY)) {
  throw new Error(`Unknown --persona ${ONLY}. Known: ${PERSONAS.map((p) => p.id).join(", ")}`);
}

// ---------------------------------------------------------------- helpers
const fmt = (t) => new Date(t).toISOString().slice(0, 10);
const roundQty = (n) => Math.round(n * 1000) / 1000; // same rounding as the server
const money = (n) => (Math.round(n * 100) / 100).toFixed(2);

// Seeded random numbers so the same --seed gives the same data.
let rngState = SEED >>> 0;
const reseed = (n) => {
  rngState = n >>> 0;
};
const random = () => {
  rngState = (rngState + 0x6d2b79f5) >>> 0;
  let t = rngState;
  t = Math.imul(t ^ (t >>> 15), t | 1);
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
};
const uniform = (a, b) => a + (b - a) * random();
const pickOne = (list) => list[Math.floor(random() * list.length)];
const shuffle = (list) => {
  const out = [...list];
  for (let i = out.length - 1; i > 0; i -= 1) {
    const j = Math.floor(random() * (i + 1));
    [out[i], out[j]] = [out[j], out[i]];
  }
  return out;
};
const normal = () => Math.sqrt(-2 * Math.log(1 - random())) * Math.cos(2 * Math.PI * random());
const gamma = (shape, scale) => {
  if (shape < 1) return gamma(shape + 1, scale) * Math.pow(random(), 1 / shape);
  const d = shape - 1 / 3;
  const c = 1 / Math.sqrt(9 * d);
  for (;;) {
    let x;
    let v;
    do {
      x = normal();
      v = 1 + c * x;
    } while (v <= 0);
    v = v * v * v;
    const u = random();
    if (u < 1 - 0.0331 * x ** 4 || Math.log(u) < 0.5 * x * x + d * (1 - v + Math.log(v))) return d * v * scale;
  }
};
const poisson = (lambda) => {
  if (lambda <= 0) return 0;
  if (lambda > 60) return Math.max(0, Math.round(lambda + Math.sqrt(lambda) * normal()));
  const limit = Math.exp(-lambda);
  let k = 0;
  let p = random();
  while (p > limit) {
    k += 1;
    p *= random();
  }
  return k;
};
const hash = (text) => [...text].reduce((h, ch) => (Math.imul(h, 31) + ch.charCodeAt(0)) >>> 0, 7);

// Daily demand noise. Counts are a gamma-Poisson mix (negative binomial, alpha = 1/8):
// a day can sell well above or below its average. Weighed items are a sum of many
// customers' purchases.
const COUNT_SHAPE = 8;
const drawDemand = (mean, unit) => {
  if (mean <= 0) return 0;
  if (unit === "kg") {
    const shape = Math.max(1.5, mean * 1.5);
    return roundQty(gamma(shape, mean / shape));
  }
  return poisson(gamma(COUNT_SHAPE, mean / COUNT_SHAPE));
};

// EAN-13 with a correct check digit. Packaged goods use India's 890 prefix;
// loose (weighed) items use the in-store "2" prefix, like a store's label printer.
const ean13 = (prefix, n) => {
  const body = (prefix + String(n).padStart(12 - prefix.length, "0")).slice(0, 12);
  const sum = [...body].reduce((acc, digit, i) => acc + Number(digit) * (i % 2 ? 3 : 1), 0);
  return body + ((10 - (sum % 10)) % 10);
};

// ---------------------------------------------------------------- calendars
const festivals = JSON.parse(fs.readFileSync(festivalsFile, "utf8")).festivals;
const festivalEffect = (t, tags) => {
  if (!tags.length) return 1;
  let factor = 1;
  for (const fest of festivals) {
    for (const date of fest.dates) {
      const offset = Math.round((Date.parse(`${date}T00:00:00Z`) - t) / DAY); // days until festival
      if (offset > fest.before || offset < -fest.after) continue;
      // Ramps up towards the day itself.
      const ramp = offset <= 0 ? 1 : 1 - (offset - 1) / (fest.before + 1) * 0.6;
      for (const tag of tags) {
        const effect = fest.effects[tag];
        if (effect) factor *= 1 + (effect - 1) * ramp;
      }
    }
  }
  return factor;
};

// Smooth monthly season curve: interpolates between mid-month values.
const seasonFactor = (season, t) => {
  const curve = SEASONS[season];
  const d = new Date(t);
  const month = d.getUTCMonth();
  if (curve[month] === 0) return 0; // out of season - not stocked
  const dayFrac = (d.getUTCDate() - 15) / 30;
  const other = dayFrac >= 0 ? (month + 1) % 12 : (month + 11) % 12;
  const otherValue = curve[other] || curve[month] * 0.5;
  return curve[month] + (otherValue - curve[month]) * Math.abs(dayFrac);
};

const WEEKDAY = {
  // Sun..Sat
  Fresh: [1.3, 0.88, 0.9, 0.93, 0.95, 1.05, 1.22],
  Packaged: [1.35, 0.86, 0.88, 0.9, 0.92, 1.08, 1.3],
  "Personal care": [1.25, 0.92, 0.95, 0.95, 0.95, 1.0, 1.15],
  Household: [1.25, 0.92, 0.95, 0.95, 0.95, 1.0, 1.15],
};
const SALARY_DAY_CATEGORIES = new Set(["Staples", "Personal Care", "Baby Care", "Household Cleaning"]);

// How often the owner normally re-orders, and how many days of sales to keep as buffer.
const reviewDays = (shelfLife) =>
  shelfLife <= 4 ? 1 : shelfLife <= 7 ? 2 : shelfLife <= 15 ? 3 : shelfLife <= 45 ? 7 : shelfLife <= 180 ? 10 : 14;
const SOLD_OUT_BUMP = 1.3;
const safetyDays = (shelfLife) => (shelfLife <= 4 ? 0.35 : shelfLife <= 15 ? 1 : shelfLife <= 180 ? 4 : 7);

// Markdown habits: how the owner discounts the oldest stock near its expiry.
const MARKDOWN = {
  standard: (p, daysLeft) => {
    const window = p.shelfLife <= 4 ? 1 : p.shelfLife <= 15 ? 2 : p.shelfLife <= 90 ? 7 : Math.round(p.shelfLife * 0.08);
    if (daysLeft > window) return 0;
    const base = p.department === "Fresh" ? [20, 30, 40] : [10, 15, 25];
    return base[Math.min(2, window - daysLeft)];
  },
  // Waits until the very end, then cuts hard.
  lateDeep: (p, daysLeft) => {
    const window = p.shelfLife <= 15 ? 1 : p.shelfLife <= 90 ? 3 : 10;
    if (daysLeft > window) return 0;
    return daysLeft <= Math.ceil(window / 2) ? 50 : 40;
  },
  none: () => 0,
};

// ---------------------------------------------------------------- products
const ALL_PRODUCTS = CATALOG.map(([sku, name, category, unit, cost, price, shelfLife, demand, season, tags], i) => ({
  sku,
  name,
  category,
  department: DEPARTMENT_OF[category],
  unit,
  cost,
  price,
  shelfLife,
  demand,
  season,
  tags,
  barcode: unit === "kg" ? ean13("2000", i + 1) : ean13("890", 100000 + i * 37),
}));
for (const p of ALL_PRODUCTS) {
  if (!SEASONS[p.season]) throw new Error(`Unknown season ${p.season} for ${p.sku}`);
  if (!DEPARTMENT_OF[p.category]) throw new Error(`Unknown category ${p.category} for ${p.sku}`);
  if (!ELASTICITY[p.category]) throw new Error(`No elasticity range for ${p.category}`);
}
if (new Set(ALL_PRODUCTS.map((p) => p.sku)).size !== ALL_PRODUCTS.length) throw new Error("Duplicate SKU in catalog");

const pickProducts = (pick) => {
  if (pick.all) return ALL_PRODUCTS;
  // A small-town shop doesn't stock what its customers don't buy (croissants, prawns...).
  const pool = pick.exclude ? ALL_PRODUCTS.filter((p) => !pick.exclude.test(p.name)) : ALL_PRODUCTS;
  const fresh = shuffle(pool.filter((p) => p.department === "Fresh"));
  const other = shuffle(pool.filter((p) => p.department !== "Fresh"));
  const nFresh = Math.round(pick.count * pick.freshShare);
  const chosen = [...fresh.slice(0, nFresh), ...other.slice(0, pick.count - nFresh)];
  return chosen.sort((a, b) => a.sku.localeCompare(b.sku));
};

// ---------------------------------------------------------------- one owner
const generatePersona = (persona, personaIndex) => {
  reseed(SEED * 7919 + hash(persona.id) + personaIndex);
  const START = END - persona.days * DAY;
  const { habits, events } = persona;
  const town = persona.town || {};
  // From this day the owner orders what FreshFlow suggests (see "follows" in personas.mjs).
  const followFrom = habits.follows ? START + Math.floor(habits.follows.fromShare * persona.days) * DAY : Infinity;
  const dayIndex = (t) => Math.round((t - START) / DAY);

  // Hot/cold spells shared by the owner's stores: a slow random walk around the season.
  const weather = new Map();
  {
    let heat = 0;
    for (let t = START; t <= END; t += DAY) {
      heat = 0.85 * heat + 0.09 * normal();
      weather.set(t, heat);
    }
  }
  const weatherEffect = (season, t) => {
    const heat = weather.get(t) || 0;
    if (["summer", "watermelon", "mango", "litchi"].includes(season)) return Math.exp(heat * 1.6);
    if (["winter", "winterVeg", "citrus"].includes(season)) return Math.exp(-heat * 1.2);
    if (season === "monsoon") return Math.exp(Math.abs(heat) * 0.5);
    return 1;
  };

  const products = pickProducts(persona.pick).map((base) => {
    const [lo, hi] = ELASTICITY[base.category];
    return {
      ...base,
      elasticity: Number(uniform(lo, hi).toFixed(2)),
      // Some products got a price rise during the year (it shows up in revenue / qty).
      priceRiseAt: persona.days > 60 && random() < 0.3 ? START + Math.floor(uniform(0.3, 0.8) * persona.days) * DAY : null,
      priceRise: uniform(1.04, 1.09),
    };
  });
  const priceOn = (p, t) => {
    const base = p.priceRiseAt && t < p.priceRiseAt ? p.price / p.priceRise : p.price;
    return Math.round(base * 100) / 100;
  };

  // ---- one-off events
  const at = ([a, b]) => START + Math.floor(uniform(a, b) * persona.days) * DAY;
  const eventFor = new Map(); // sku -> { kind, at }
  const markEvents = (spec, kind, pool) => {
    if (!spec) return;
    for (const p of shuffle(pool.filter((q) => !eventFor.has(q.sku))).slice(0, spec.count)) {
      eventFor.set(p.sku, { kind, at: at(spec.atShare), to: spec.to });
    }
  };
  markEvents(events.deadStock, "dead", products.filter((p) => p.shelfLife >= 180));
  markEvents(events.launches, "launch", products.filter((p) => p.season === "flat"));
  markEvents(events.discontinued, "discontinued", products.filter((p) => p.season === "flat"));

  let closed = () => false;
  if (events.closure) {
    const fest = festivals.find((f) => f.name === events.closure.festival);
    const date = fest?.dates.map((d) => Date.parse(`${d}T00:00:00Z`)).find((d) => d > START + 30 * DAY && d < END - 10 * DAY);
    if (date) {
      const from = date - events.closure.daysBefore * DAY;
      const to = from + events.closure.length * DAY;
      closed = (t) => t >= from && t < to;
      events.closure.from = fmt(from);
      events.closure.to = fmt(to - DAY);
    }
  }
  const lastUploadedDay = END - (events.uploadLagDays || 0) * DAY; // sales on/after this are not in the CSVs

  // ---- planned discounts (price tests / promotions), per store
  const plans = new Map(); // `${store}:${sku}` -> [{ from, to, pct, kind }]
  const schedule = (spec, kind, eligible) => {
    if (!spec) return;
    for (const store of persona.stores) {
      for (let t = START + 14 * DAY; t < END; t += spec.everyDays * DAY) {
        for (const p of products) {
          if (!eligible(p) || random() >= spec.share) continue;
          const key = `${store.code}:${p.sku}`;
          if (!plans.has(key)) plans.set(key, []);
          plans.get(key).push({ from: t, to: t + spec.lengthDays * DAY, pct: pickOne(spec.levels), kind });
        }
      }
    }
  };
  schedule(habits.priceTests, "test", (p) => p.shelfLife > 4);
  schedule(habits.promos, "promo", (p) => p.shelfLife > 5);

  // ---- simulate
  const inventoryRows = [];
  const salesByMonth = new Map();
  const truthSeries = [];
  const stats = new Map(); // category -> totals
  const addStat = (category, key, qty, value = 0) => {
    if (!stats.has(category)) stats.set(category, { received: 0, sold: 0, wasted: 0, wastedValue: 0, revenue: 0 });
    const s = stats.get(category);
    s[key] += qty;
    if (key === "wasted") s.wastedValue += value;
  };
  const counters = { stockouts: 0, missedDeliveries: 0, riskLots: 0, discountDays: 0 };
  const split = { before: { received: 0, wasted: 0, stockouts: 0, days: 0 }, after: { received: 0, wasted: 0, stockouts: 0, days: 0 } };
  const half = (t) => (t >= followFrom ? split.after : split.before);
  const markdown = MARKDOWN[habits.markdown];
  const days = persona.days + 1;

  persona.stores.forEach((store, storeIndex) => {
    for (const p of products) {
      const storeMix = store.mix[p.category] ?? 1;
      const base = p.demand * store.size * storeMix * Math.exp(0.18 * normal()); // every store differs a bit
      const [freshRange, otherRange] = habits.overOrder;
      const overOrder = uniform(...(p.department === "Fresh" ? freshRange : otherRange));
      const R = habits.bulkReviewDays && p.department !== "Fresh" && p.shelfLife > 30
        ? habits.bulkReviewDays
        : Math.max(1, Math.round(reviewDays(p.shelfLife) * habits.reviewScale));
      const safety = safetyDays(p.shelfLife);
      const event = eventFor.get(p.sku);
      const planned = plans.get(`${store.code}:${p.sku}`) || [];
      const openingGuess = events.openingGuess ? uniform(...events.openingGuess) : 1;
      const recentSales = []; // last 14 days actually sold
      const batches = []; // { received, expiry, qty, remaining }
      const trueMean = new Array(days).fill(0);
      // per day: "1" the owner can order, "0" cannot (closed, not launched yet,
      // discontinued), "s" out of season (not ordered; sells off what is left)
      const orderable = new Array(days).fill("0");
      let nextReview = START;
      let lastPromoEnd = null;
      let lastPromoPct = 0;
      const riskLotDay =
        events.riskLots && p.department !== "Fresh" && p.shelfLife >= 60 && random() < events.riskLots
          ? END - Math.floor(uniform(4, 20)) * DAY
          : null;

      const launched = (t) => !(event?.kind === "launch" && t < event.at);
      const ordering = (t) => launched(t) && !(event?.kind === "discontinued" && t >= event.at);
      const baseDemand = (t) => {
        if (!launched(t)) return 0;
        let mean =
          base *
          seasonFactor(p.season, t) *
          WEEKDAY[p.department][new Date(t).getUTCDay()] *
          (SALARY_DAY_CATEGORIES.has(p.category) && new Date(t).getUTCDate() <= 7 ? 1.18 : 1) *
          festivalEffect(t, p.tags) *
          weatherEffect(p.season, t) *
          (1 + 0.06 * ((t - START) / (365 * DAY))) * // slow growth
          (town.marketDay !== undefined && new Date(t).getUTCDay() === town.marketDay ? town.marketBoost : 1) *
          (town.harvest?.months.includes(new Date(t).getUTCMonth()) ? town.harvest.boost : 1);
        if (events.rampUp) mean *= events.rampUp + (1 - events.rampUp) * Math.min(1, (t - START) / (persona.days * DAY));
        if (event?.kind === "dead" && t >= event.at) mean *= event.to;
        return mean;
      };

      for (let t = START; t <= END; t += DAY) {
        const inSeason = seasonFactor(p.season, t) > 0;
        const isClosed = closed(t);
        const onShelf = () => batches.filter((b) => b.remaining > 0 && b.received <= t && b.expiry > t);

        orderable[dayIndex(t)] = !inSeason ? "s" : ordering(t) && !isClosed ? "1" : "0";
        // Out of season the owner stops ordering; when it comes back they start
        // from a guess again, not from the empty weeks.
        if (!inSeason) recentSales.length = 0;

        // ---- deliveries (morning)
        if (t >= nextReview && inSeason && ordering(t) && !isClosed) {
          nextReview = t + R * DAY;
          const recentAvg = recentSales.length >= 7 ? recentSales.reduce((a, b) => a + b, 0) / recentSales.length : null;
          const guess = (event?.kind === "launch" ? uniform(0.7, 1.5) : openingGuess) * base * seasonFactor(p.season, t);
          const plan = recentAvg ?? guess;
          const stock = onShelf().reduce((sum, b) => sum + b.remaining, 0);
          let qty = plan * (R + safety) * overOrder - stock;
          if (t >= followFrom) {
            // Following FreshFlow: order the forecast for the days until the next
            // delivery plus a buffer for a busy day, minus the stock that will still be
            // good by then. The forecast is the true demand with a forecast's error.
            let m = 0;
            let v = 0;
            for (let k = 0; k < R; k += 1) {
              const mu = baseDemand(t + k * DAY) * (seasonFactor(p.season, t + k * DAY) > 0 ? 1 : 0.3);
              m += mu;
              v += mu + (mu * mu) / COUNT_SHAPE;
            }
            const z = p.shelfLife <= 7 ? 0.9 : p.shelfLife <= 30 ? 1.6 : 2.6;
            const usable = onShelf().filter((b) => b.expiry > t + R * DAY).reduce((sum, b) => sum + b.remaining, 0);
            qty = m * Math.exp(0.1 * normal()) + z * Math.sqrt(v) - usable;
          }
          // Weighed items come in whole kilos; everything else in whole pieces.
          qty = p.unit === "kg" ? Math.max(1, Math.round(qty)) : Math.ceil(qty);
          if (qty > 0) {
            if (t < END && random() < habits.missedDeliveries) {
              counters.missedDeliveries += 1; // supplier didn't turn up - try again tomorrow
              nextReview = t + DAY;
            } else {
              const life = p.department === "Fresh"
                ? p.shelfLife - (random() < 0.2 ? 1 : 0)
                : Math.max(3, Math.round(p.shelfLife * uniform(0.55, 0.95)));
              batches.push({ received: t, expiry: t + Math.max(1, life) * DAY, qty, remaining: qty });
            }
          }
        }
        if (riskLotDay === t && t < followFrom && inSeason && ordering(t)) {
          const life = Math.round(uniform(10, 24));
          const qty = Math.ceil(base * seasonFactor(p.season, t) * life * uniform(2.2, 3.2)) || 0;
          if (qty > 0) {
            batches.push({ received: t, expiry: t + life * DAY, qty, remaining: qty, tag: "X" });
            counters.riskLots += 1;
          }
        }

        const mean0 = baseDemand(t) * (inSeason ? 1 : 0.3);
        trueMean[dayIndex(t)] = isClosed ? 0 : mean0;
        if (t >= END || isClosed) {
          if (isClosed) recentSales.push(0);
          continue; // the last day is "today": stock is in, no sales yet
        }

        // ---- sales (oldest received first, same order as the server)
        const shelf = onShelf().sort((a, b) => a.received - b.received || a.expiry - b.expiry);
        const available = roundQty(shelf.reduce((sum, b) => sum + b.remaining, 0));
        let sold = 0;
        let discount = 0;
        let soldOut = false;
        if (available > 0 || mean0 > 0) {
          const oldest = shelf[0];
          const md = oldest ? markdown(p, Math.round((oldest.expiry - t) / DAY)) : 0;
          const plannedToday = planned.find((x) => t >= x.from && t < x.to);
          discount = Math.max(md, plannedToday?.pct || 0);
          if (plannedToday && plannedToday.pct >= md) {
            lastPromoEnd = plannedToday.to;
            lastPromoPct = plannedToday.pct;
          }
          // The hidden truth the app has to learn: sales x (1 - d)^-elasticity.
          let mean = mean0 * Math.pow(1 - discount / 100, -p.elasticity);
          // Shoppers who stocked up during a promotion buy less for a week after it.
          if (habits.pullForward && STOCKPILE.has(p.category) && lastPromoEnd && t >= lastPromoEnd && t < lastPromoEnd + 7 * DAY && !plannedToday) {
            mean *= 1 - 0.3 * (lastPromoPct / 30);
          }
          const demand = drawDemand(mean, p.unit);
          sold = roundQty(Math.min(demand, available));
          soldOut = demand > available + 0.001;
          if (demand > available + 0.001 && inSeason && launched(t)) {
            counters.stockouts += 1;
            half(t).stockouts += 1;
          }
          half(t).days += 1;

          let left = sold;
          for (const b of shelf) {
            if (left <= 0) break;
            const take = roundQty(Math.min(b.remaining, left));
            b.remaining = roundQty(b.remaining - take);
            left = roundQty(left - take);
          }
        }
        // The owner sees the shelf empty and remembers it sold out: they count a
        // little more than was sold (otherwise an under-ordering owner orders less
        // every time and the product dies out).
        recentSales.push(soldOut ? roundQty(Math.max(sold * SOLD_OUT_BUMP, sold + 1)) : sold);
        if (recentSales.length > 14) recentSales.shift();

        if (sold > 0) {
          const revenue = sold * priceOn(p, t) * (1 - discount / 100);
          addStat(p.category, "sold", sold);
          addStat(p.category, "revenue", revenue);
          if (discount > 0) counters.discountDays += 1;
          if (t < lastUploadedDay) {
            const month = fmt(t).slice(0, 7);
            if (!salesByMonth.has(month)) salesByMonth.set(month, []);
            salesByMonth.get(month).push([fmt(t), store.code, p.sku, sold, money(revenue), discount]);
          }
        }
      }

      // ---- this product-store's batches
      let wasted = 0;
      for (const b of batches) {
        const id = `B${storeIndex + 1}-${fmt(b.received).replaceAll("-", "").slice(2)}-${p.sku}${b.tag ? `-${b.tag}` : ""}`;
        inventoryRows.push([fmt(b.received), store.code, p.sku, id, b.qty, fmt(b.expiry)]);
        addStat(p.category, "received", b.qty);
        if (b.expiry <= END) {
          half(b.expiry).received += b.qty;
          half(b.expiry).wasted += b.remaining;
        }
        if (b.expiry <= END && b.remaining > 0) {
          addStat(p.category, "wasted", b.remaining, b.remaining * p.cost);
          wasted += b.remaining;
        }
      }
      truthSeries.push({
        store: store.code,
        sku: p.sku,
        overOrder: Number(overOrder.toFixed(3)),
        reviewDays: R,
        wasted: roundQty(wasted),
        mean: trueMean.map((v) => Math.round(v * 1000) / 1000),
        orderable: orderable.join(""),
      });
    }
  });

  // ---- write files
  const out = path.join(dir, "users", persona.id);
  const write = (file, lines) => {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, lines.join("\n") + "\n");
  };
  for (const sub of ["inventory", "sales"]) {
    const target = path.join(out, sub);
    if (fs.existsSync(target)) for (const f of fs.readdirSync(target)) if (f.endsWith(".csv")) fs.unlinkSync(path.join(target, f));
  }

  write(path.join(out, "stores.csv"), [
    "store_code,name,location",
    ...persona.stores.map((s) => `${s.code},${s.name},"${s.location}"`),
  ]);
  write(path.join(out, "products.csv"), [
    "sku,name,category,cost_price,selling_price,unit,shelf_life,barcode",
    ...products
      .filter((p) => !(eventFor.get(p.sku)?.kind === "launch" && eventFor.get(p.sku).at > END))
      .map((p) => `${p.sku},"${p.name}","${p.category}",${p.cost},${p.price},${p.unit},${p.shelfLife},${p.barcode}`),
  ]);

  inventoryRows.sort((a, b) => a[0].localeCompare(b[0]) || a[1].localeCompare(b[1]) || a[2].localeCompare(b[2]));
  const inventoryHeader = "batch_id,sku,store_code,quantity_current,quantity_received,expiry_date,received_date";
  const inventoryFiles = Math.max(1, Math.ceil(inventoryRows.length / INVENTORY_ROWS_PER_FILE));
  for (let i = 0; i < inventoryFiles; i += 1) {
    const part = inventoryRows.slice(i * INVENTORY_ROWS_PER_FILE, (i + 1) * INVENTORY_ROWS_PER_FILE);
    write(path.join(out, "inventory", `inventory-part-${i + 1}-of-${inventoryFiles}.csv`), [
      inventoryHeader,
      ...part.map(([received, st, sku, id, qty, expiry]) => `${id},${sku},${st},${qty},${qty},${expiry},${received}`),
    ]);
  }

  let salesRows = 0;
  for (const [month, rows] of [...salesByMonth.entries()].sort()) {
    rows.sort((a, b) => a[0].localeCompare(b[0]) || a[1].localeCompare(b[1]) || a[2].localeCompare(b[2]));
    salesRows += rows.length;
    write(path.join(out, "sales", `sales-${month}.csv`), [
      "sku,store_code,quantity_sold,date,revenue,discount_applied",
      ...rows.map(([date, st, sku, qty, revenue, disc]) => `${sku},${st},${qty},${date},${revenue},${disc}`),
    ]);
  }

  const totals = [...stats.values()].reduce(
    (acc, s) => ({
      received: acc.received + s.received,
      wasted: acc.wasted + s.wasted,
      wastedValue: acc.wastedValue + s.wastedValue,
      revenue: acc.revenue + s.revenue,
    }),
    { received: 0, wasted: 0, wastedValue: 0, revenue: 0 },
  );
  const truth = {
    persona: persona.id,
    title: persona.title,
    start: fmt(START),
    end: fmt(END),
    lastUploadedSalesDay: fmt(lastUploadedDay - DAY),
    seed: SEED,
    noise: { counts: `negative binomial, alpha ${1 / COUNT_SHAPE}`, weighed: "gamma, shape max(1.5, 1.5 x mean)" },
    discountResponse: "sales x (1 - discount)^-elasticity",
    habits: persona.habits,
    events: {
      ...persona.events,
      products: Object.fromEntries([...eventFor.entries()].map(([sku, e]) => [sku, { kind: e.kind, date: fmt(e.at) }])),
    },
    totals: {
      received: Math.round(totals.received),
      wasted: Math.round(totals.wasted),
      wastedValue: Math.round(totals.wastedValue),
      revenue: Math.round(totals.revenue),
    },
    products: Object.fromEntries(
      products.map((p) => [p.sku, { category: p.category, unit: p.unit, cost: p.cost, price: p.price, shelfLife: p.shelfLife, elasticity: p.elasticity }]),
    ),
    plannedDiscounts: [...plans.entries()].flatMap(([key, list]) =>
      list.map((x) => ({ key, from: fmt(x.from), to: fmt(x.to - DAY), pct: x.pct, kind: x.kind })),
    ),
    series: truthSeries,
  };
  fs.writeFileSync(path.join(out, "truth.json.gz"), zlib.gzipSync(JSON.stringify(truth)));

  // ---- summary
  console.log(`\n${persona.id} - ${persona.title} (${persona.owner})`);
  console.log(`  ${fmt(START)} -> ${fmt(END)}, ${persona.stores.length} store(s), ${products.length} products`);
  console.log(`  ${inventoryRows.length} batches in ${inventoryFiles} inventory file(s), ${salesRows} sales rows in ${salesByMonth.size} monthly file(s)`);
  console.log(
    `  ${counters.stockouts} stockout store-days, ${counters.missedDeliveries} missed deliveries, ${counters.discountDays} discounted sale-days, ${counters.riskLots} over-sized short-dated lots`,
  );
  if (events.closure?.from) console.log(`  closed ${events.closure.from} -> ${events.closure.to}`);
  if (events.uploadLagDays) console.log(`  last ${events.uploadLagDays} day(s) of sales not uploaded`);
  const pct = totals.received ? (100 * totals.wasted) / totals.received : 0;
  console.log(`  waste ${pct.toFixed(1)}% of units received, Rs ${Math.round(totals.wastedValue).toLocaleString("en-IN")} at cost`);
  if (habits.follows) {
    for (const [name, x] of Object.entries(split)) {
      console.log(`  ${name === "before" ? "before FreshFlow" : "following FreshFlow"} (from ${fmt(followFrom)}): waste ${((100 * x.wasted) / x.received).toFixed(1)}%, sold out on ${((100 * x.stockouts) / x.days).toFixed(1)}% of product-days`);
    }
  }
};

PERSONAS.forEach((persona, i) => {
  if (!ONLY || persona.id === ONLY) generatePersona(persona, i);
});
