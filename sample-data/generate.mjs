// Demo data generator for FreshFlow - a year in the life of 3 departmental stores.
// Not part of the app. Run it manually (re-run on presentation day so fresh food
// lines up with the date you present):
//
//   node sample-data/generate.mjs                     # data ending today
//   node sample-data/generate.mjs --end 2027-01-15    # data ending on that date
//   node sample-data/generate.mjs --days 180 --seed 7 # shorter history / other randomness
//
// It simulates every day: customer demand (weekday, season, weather, festivals,
// discounts, slow growth), the store manager re-ordering from recent sales,
// deliveries with real expiry dates, near-expiry markdowns, missed deliveries
// (stockouts) and stock that expires unsold (waste).
//
// Output (upload in this order - see sample-data/README.md):
//   stores.csv, products.csv, inventory/*.csv, sales/sales-YYYY-MM.csv
// Inventory rows are written as received (quantity_current = quantity_received);
// uploading the sales files then takes stock from the right batches, exactly the
// way the server does, so what is left afterwards is the true end-of-year stock.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { CATALOG, SEASONS, STORES, DEPARTMENT_OF } from "./catalog.mjs";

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
const HISTORY_DAYS = Number(args.days || 365);
const START = END - HISTORY_DAYS * DAY;
const SEED = Number(args.seed || 42);
const INVENTORY_ROWS_PER_FILE = 12_000; // keeps each file well under Vercel's 4.5 MB upload cap

// ---------------------------------------------------------------- helpers
const fmt = (t) => new Date(t).toISOString().slice(0, 10);
const roundQty = (n) => Math.round(n * 1000) / 1000; // same rounding as the server
const money = (n) => (Math.round(n * 100) / 100).toFixed(2);

// Seeded random numbers so the same --seed gives the same data.
let rngState = SEED >>> 0;
const random = () => {
  rngState = (rngState + 0x6d2b79f5) >>> 0;
  let t = rngState;
  t = Math.imul(t ^ (t >>> 15), t | 1);
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
};
const uniform = (a, b) => a + (b - a) * random();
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

// Hot/cold spells shared by all stores: a slow random walk around the season.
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

// ---------------------------------------------------------------- products
const products = CATALOG.map(([sku, name, category, unit, cost, price, shelfLife, demand, season, tags], i) => ({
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
  // Some products got a price rise during the year (it shows up in revenue / qty).
  priceRiseAt: random() < 0.3 ? START + Math.floor(uniform(0.3, 0.8) * HISTORY_DAYS) * DAY : null,
  priceRise: uniform(1.04, 1.09),
}));
for (const p of products) {
  if (!SEASONS[p.season]) throw new Error(`Unknown season ${p.season} for ${p.sku}`);
  if (!DEPARTMENT_OF[p.category]) throw new Error(`Unknown category ${p.category} for ${p.sku}`);
}
if (new Set(products.map((p) => p.sku)).size !== products.length) throw new Error("Duplicate SKU in catalog");

const priceOn = (p, t) => {
  const base = p.priceRiseAt && t < p.priceRiseAt ? p.price / p.priceRise : p.price;
  return Math.round(base * 100) / 100;
};

// How often the manager re-orders, and how many days of sales to keep as buffer.
const reviewDays = (shelfLife) =>
  shelfLife <= 2 ? 1 : shelfLife <= 4 ? 1 : shelfLife <= 7 ? 2 : shelfLife <= 15 ? 3 : shelfLife <= 45 ? 7 : shelfLife <= 180 ? 10 : 14;
const safetyDays = (shelfLife) => (shelfLife <= 4 ? 0.35 : shelfLife <= 15 ? 1 : shelfLife <= 180 ? 4 : 7);

// Markdown rules: when the oldest stock is this close to expiry, discount it.
const markdown = (p, daysLeft, store) => {
  const window = p.shelfLife <= 4 ? 1 : p.shelfLife <= 15 ? 2 : p.shelfLife <= 90 ? 7 : Math.round(p.shelfLife * 0.08);
  if (daysLeft > window) return 0;
  const base = p.department === "Fresh" ? [20, 30, 40] : [10, 15, 25];
  const pct = base[Math.min(2, window - daysLeft)];
  return store.code === "ST-003" && pct < 40 ? pct - 5 : pct; // the small store discounts a bit less
};

// ---------------------------------------------------------------- simulate
const inventoryRows = [];
const salesByMonth = new Map();
const stats = new Map(); // category -> { received, sold, wasted, value }
const addStat = (category, key, qty, value = 0) => {
  if (!stats.has(category)) stats.set(category, { received: 0, sold: 0, wasted: 0, wastedValue: 0 });
  const s = stats.get(category);
  s[key] += qty;
  if (key === "wasted") s.wastedValue += value;
};
let stockouts = 0;
let missedDeliveries = 0;
let demoRiskLots = 0;

STORES.forEach((store, storeIndex) => {
  for (const p of products) {
    const storeMix = store.mix[p.category] ?? 1;
    const base = p.demand * store.size * storeMix * Math.exp(0.18 * normal()); // every store differs a bit
    const overOrder = p.department === "Fresh" ? uniform(1.0, 1.5) : uniform(1.0, 1.25);
    const R = reviewDays(p.shelfLife);
    const safety = safetyDays(p.shelfLife);
    const recentSales = []; // last 14 days actually sold
    const batches = []; // { id, received, expiry, qty, remaining }
    let nextReview = START;
    // A few packaged products get a too-big, short-dated delivery near the end,
    // so the risk report has something to warn about on presentation day.
    const demoRiskDay =
      p.department !== "Fresh" && p.shelfLife >= 60 && random() < 0.05
        ? END - Math.floor(uniform(4, 20)) * DAY
        : null;

    const expectedDemand = (t) =>
      base *
      seasonFactor(p.season, t) *
      WEEKDAY[p.department][new Date(t).getUTCDay()] *
      (SALARY_DAY_CATEGORIES.has(p.category) && new Date(t).getUTCDate() <= 7 ? 1.18 : 1) *
      festivalEffect(t, p.tags) *
      weatherEffect(p.season, t) *
      (1 + 0.06 * ((t - START) / (365 * DAY))); // slow growth

    for (let t = START; t <= END; t += DAY) {
      const inSeason = seasonFactor(p.season, t) > 0;
      const onShelf = () => batches.filter((b) => b.remaining > 0 && b.received <= t && b.expiry > t);

      // ---- deliveries (morning)
      if (t >= nextReview && inSeason) {
        nextReview = t + R * DAY;
        const recentAvg = recentSales.length >= 7 ? recentSales.reduce((a, b) => a + b, 0) / recentSales.length : null;
        const plan = recentAvg ?? base * seasonFactor(p.season, t);
        const stock = onShelf().reduce((sum, b) => sum + b.remaining, 0);
        let qty = plan * (R + safety) * overOrder - stock;
        // Weighed items come in whole kilos; everything else in whole pieces.
        qty = p.unit === "kg" ? Math.max(1, Math.round(qty)) : Math.ceil(qty);
        if (qty > 0) {
          if (t < END && random() < 0.025) {
            missedDeliveries += 1; // supplier didn't turn up - try again tomorrow
            nextReview = t + DAY;
          } else {
            const life = p.department === "Fresh"
              ? p.shelfLife - (random() < 0.2 ? 1 : 0)
              : Math.max(3, Math.round(p.shelfLife * uniform(0.55, 0.95)));
            batches.push({ received: t, expiry: t + Math.max(1, life) * DAY, qty, remaining: qty });
          }
        }
      }
      if (demoRiskDay === t) {
        const life = Math.round(uniform(10, 24));
        const qty = Math.ceil(base * seasonFactor(p.season, t) * life * uniform(2.2, 3.2)) || 0;
        if (qty > 0 && inSeason) {
          batches.push({ received: t, expiry: t + life * DAY, qty, remaining: qty, tag: "X" });
          demoRiskLots += 1;
        }
      }

      if (t >= END) continue; // the last day is "today": stock is in, no sales yet

      // ---- sales (FIFO over what is on the shelf today, same order as the server)
      const shelf = onShelf().sort((a, b) => a.received - b.received || a.expiry - b.expiry);
      const available = roundQty(shelf.reduce((sum, b) => sum + b.remaining, 0));
      let sold = 0;
      let discount = 0;
      if (inSeason || available > 0) {
        const oldest = shelf[0];
        discount = oldest ? markdown(p, Math.round((oldest.expiry - t) / DAY), store) : 0;
        const lift = 1 + 2.0 * (discount / 100); // shoppers react to discounts
        const mean = expectedDemand(t) * lift * (inSeason ? 1 : 0.3);
        let demand;
        if (p.unit === "kg") {
          // Sum of many customers' weighed purchases.
          demand = mean > 0 ? gamma(Math.max(1.5, mean * 1.5), mean / Math.max(1.5, mean * 1.5)) : 0;
          demand = roundQty(demand);
        } else {
          demand = poisson(gamma(8, mean / 8)); // overdispersed counts
        }
        sold = roundQty(Math.min(demand, available));
        if (demand > available + 0.001 && inSeason) stockouts += 1;

        let left = sold;
        for (const b of shelf) {
          if (left <= 0) break;
          const take = roundQty(Math.min(b.remaining, left));
          b.remaining = roundQty(b.remaining - take);
          left = roundQty(left - take);
        }
      }
      recentSales.push(sold);
      if (recentSales.length > 14) recentSales.shift();

      if (sold > 0) {
        const month = fmt(t).slice(0, 7);
        if (!salesByMonth.has(month)) salesByMonth.set(month, []);
        const revenue = sold * priceOn(p, t) * (1 - discount / 100);
        salesByMonth.get(month).push([fmt(t), store.code, p.sku, sold, money(revenue), discount]);
        addStat(p.category, "sold", sold);
      }
    }

    // ---- write this product-store's batches
    for (const b of batches) {
      const id = `B${storeIndex + 1}-${fmt(b.received).replaceAll("-", "").slice(2)}-${p.sku}${b.tag ? `-${b.tag}` : ""}`;
      inventoryRows.push([fmt(b.received), store.code, p.sku, id, b.qty, fmt(b.expiry)]);
      addStat(p.category, "received", b.qty);
      if (b.expiry <= END && b.remaining > 0) addStat(p.category, "wasted", b.remaining, b.remaining * p.cost);
    }
  }
});

// ---------------------------------------------------------------- write files
const write = (file, lines) => {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, lines.join("\n") + "\n");
};
const clearDir = (sub) => {
  const target = path.join(dir, sub);
  if (fs.existsSync(target)) for (const f of fs.readdirSync(target)) if (f.endsWith(".csv")) fs.unlinkSync(path.join(target, f));
};
clearDir("inventory");
clearDir("sales");

write(path.join(dir, "stores.csv"), [
  "store_code,name,location",
  ...STORES.map((s) => `${s.code},${s.name},"${s.location}"`),
]);
write(path.join(dir, "products.csv"), [
  "sku,name,category,cost_price,selling_price,unit,shelf_life,barcode",
  ...products.map((p) => `${p.sku},"${p.name}","${p.category}",${p.cost},${p.price},${p.unit},${p.shelfLife},${p.barcode}`),
]);

inventoryRows.sort((a, b) => a[0].localeCompare(b[0]) || a[1].localeCompare(b[1]) || a[2].localeCompare(b[2]));
const inventoryHeader = "batch_id,sku,store_code,quantity_current,quantity_received,expiry_date,received_date";
const inventoryFiles = Math.ceil(inventoryRows.length / INVENTORY_ROWS_PER_FILE);
for (let i = 0; i < inventoryFiles; i += 1) {
  const part = inventoryRows.slice(i * INVENTORY_ROWS_PER_FILE, (i + 1) * INVENTORY_ROWS_PER_FILE);
  write(path.join(dir, "inventory", `inventory-part-${i + 1}-of-${inventoryFiles}.csv`), [
    inventoryHeader,
    ...part.map(([received, store, sku, id, qty, expiry]) => `${id},${sku},${store},${qty},${qty},${expiry},${received}`),
  ]);
}

let salesRows = 0;
for (const [month, rows] of [...salesByMonth.entries()].sort()) {
  rows.sort((a, b) => a[0].localeCompare(b[0]) || a[1].localeCompare(b[1]) || a[2].localeCompare(b[2]));
  salesRows += rows.length;
  write(path.join(dir, "sales", `sales-${month}.csv`), [
    "sku,store_code,quantity_sold,date,revenue,discount_applied",
    ...rows.map(([date, store, sku, qty, revenue, discount]) => `${sku},${store},${qty},${date},${revenue},${discount}`),
  ]);
}

// ---------------------------------------------------------------- summary
console.log(`FreshFlow sample data: ${fmt(START)} -> ${fmt(END)} (today = ${fmt(END)}, seed ${SEED})`);
console.log(`  ${STORES.length} stores, ${products.length} products`);
console.log(`  ${inventoryRows.length} batches in ${inventoryFiles} inventory file(s)`);
console.log(`  ${salesRows} sales rows in ${salesByMonth.size} monthly file(s)`);
console.log(`  ${stockouts} store-days with a stockout, ${missedDeliveries} missed deliveries, ${demoRiskLots} over-sized short-dated lots for the risk demo`);
console.log("\n  Category               received      sold    wasted  waste%  waste value");
for (const [category, s] of [...stats.entries()].sort()) {
  const pct = s.received ? (100 * s.wasted) / s.received : 0;
  console.log(
    `  ${category.padEnd(22)} ${String(Math.round(s.received)).padStart(9)} ${String(Math.round(s.sold)).padStart(9)} ${String(Math.round(s.wasted)).padStart(9)} ${pct.toFixed(1).padStart(6)}%  Rs ${Math.round(s.wastedValue).toLocaleString("en-IN")}`,
  );
}
