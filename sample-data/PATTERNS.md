# Sample data: who the demo owners are and how their data behaves

`node sample-data/generate.mjs` builds five demo accounts. Each one is a different
store owner, with their own habits and their own data problems, so the app can be
shown on the situations a real departmental store runs into. The settings live
in `personas.mjs`; this file explains them in plain words. Keep the two in step.

Every account is written to `sample-data/users/<id>/`:

| File | What it is |
|---|---|
| `stores.csv`, `products.csv` | Upload first |
| `inventory/*.csv` | Every delivery (batch) with its received and expiry date |
| `sales/sales-YYYY-MM.csv` | One row per product, store and day, with the discount given that day |
| `truth.json.gz` | **Never uploaded.** What really drove the data: each product's hidden discount response, the true average demand for every day, waste. Used by `AIModel/replay.py` to check the system against the truth |

The quickest way to load them all is `node server/scripts/load-sample.mjs` (see
`README.md` in this folder).

---

## Patterns every owner shares

These are how customers behave. They are the same for all five accounts.

**Sales are not a straight line.** A product that sells "2 a day" on average sells
0 on some days and 5 on others. Counts follow a negative binomial spread (more
uneven than a plain Poisson): for a slow seller, two weeks in a row can easily be
8 and 25. Loose items sold by weight (kg) vary less, because they are the sum of
many customers' purchases.

**Weekly rhythm.** Weekends (Saturday, Sunday) sell 20-35% more than mid-week.

**Seasons.** Each product follows a monthly curve: summer drinks and curd peak in
May-June, ghee and full-cream milk in winter, mosquito repellent in the monsoon.
Mangoes, litchis, watermelon and winter vegetables are only stocked in season.

**Weather.** Hot or cold spells of a few days push seasonal items up or down.

**Festivals.** Diwali, Navratri, Holi, Eid, Raksha Bandhan, Ganesh Chaturthi,
Christmas and New Year lift tagged products (sweets, puja items, ghee, dry fruit,
cleaning, beverages, cakes), ramping up over the days before. Dates are in
`AIModel/app/festivals.json`, shared with the model.

**Salary week.** Staples, personal care, baby care and cleaning sell about 18% more
in the first 7 days of the month.

**Slow growth.** Demand grows about 6% over a year.

**Discounts work differently for every product.** This is the pattern the system
has to learn. A discount of `d` multiplies sales by `(1 - d)^-e`, where `e` (the
elasticity) is fixed for each product but **hidden from the app**. It is drawn
from a range per category:

| Category | Elasticity range | What it means |
|---|---|---|
| Health & OTC | 0.4 - 1.1 | People buy medicine when they need it; discounts barely help |
| Staples, Baby Care | 0.6 - 1.5 | Loyal, need-based buying; discounts mostly give away profit |
| Dairy, Eggs & Meat | 1.0 - 2.2 | Moderate |
| Fruits & Vegetables, Bakery, Breakfast | 1.3 - 2.8 | Moderate to strong |
| Household Cleaning | 1.2 - 2.8 | Moderate to strong |
| Beverages, Frozen, Snacks | 1.8 - 3.8 | Impulse buys, strong response |
| Personal Care (shampoo etc.) | 1.5 - 4.5 | Brand switching: some products respond very strongly |

As an example, with e = 2 a 10% discount sells about 23% more. A discount earns
more profit only when e is large compared with the margin. For a ₹200 shampoo that
costs ₹140, a small discount pays only if e is above about 3.3. So for some
shampoos the best everyday price is a small discount, and for others it is full
price. The only way to tell is from sales at different prices.

A discount in the data applies to that product's whole shelf in that store for the
day (one price per product per day), and sales are taken from the oldest batch
first, the same as the server does.

**Stockouts hide demand.** When the shelf runs out, sales stop at what was there.
The model finds those days by replaying the stock, and estimates what would have
sold (demand was *at least* what sold). A shop that runs out most days records its
stock, not its customers; forecasting from those sales would keep its shelf short
for ever.

## How every owner orders

All seven owners re-order the same basic way, with their own sizes and timing
(below): on an order day, the average of the last two weeks' sales times the days
until the next order plus a small buffer, minus what is on the shelf.

- A day the shelf emptied is remembered as about 30% more than what sold (the owner
  saw the empty shelf). Without that, an owner who under-orders would order less
  every time and the product would die out.
- Out of season (mangoes in winter) they stop ordering. When the season comes back
  they start from a guess, not from the empty weeks.
- When the supplier misses a delivery, they order again the next day.
- **Expired stock is taken off the shelf** a few days after it expires (1 day for
  the careful owners, 3 for the kirana, 5 for the bulk buyer). The loader records
  that as a write-off: it leaves the shelf lists but still counts as waste.
- **Fresh food that lasts a week or less** (milk, bread, curd, vegetables, meat) is
  thrown out the day it expires. The app only suggests how much of it to order.

---

## The seven owners

Five are in metro cities (Delhi NCR, Mumbai, Bengaluru, Kochi). Two are small-town
stores: a tier-3 kirana and a tier-2 supermarket that follows FreshFlow.

### 1. `mega-mart`: well-run 3-store chain (Riya Malhotra)

**Data:** 3 stores (Noida, Rohini, North Campus), all 266 products, 1 year.

**Habits:**
- Re-orders from the last two weeks of sales, with a modest buffer.
- Gives standard markdowns near expiry: fresh 20-40% in the last days, packaged
  10-25% in the last week, long-life items in the last 8% of their life.
- **Runs price tests**: every 4 weeks, about 8% of products in each store get a
  planned 5/10/15/20% discount for a week. This price variation is what lets the
  system learn each product's real discount response.
- The supplier misses about 2% of deliveries, which causes stockouts.

**Events:**
- 5 new products are launched between months 7 and 9. They have short histories,
  so the report should mark them as "estimate".
- 3 products are discontinued in months 10-11, so they sell out and disappear.
- A few long-life products get one over-sized, short-dated lot in the last 3 weeks.
  These are the at-risk batches the report has to catch today.
- The North Campus store sells more snacks, frozen food and drinks, and far less
  baby care.

**What the report should show:** "Enough data" for most products, with concrete
order quantities and price suggestions backed by the price tests. A small "Do
today" list, mostly the short-dated lots. Waste is about 1.5% of sales.

### 2. `bulk-buyer`: single store that buys in bulk (Harish Gupta)

**Data:** 1 store (Lajpat Nagar), 120 products (mostly packaged, 15% fresh),
1 year.

**Habits:**
- **Over-orders**: buys non-fresh items in big lots **once a month** to get
  supplier deals, ordering 1.6-2.6 times what sells.
- **Discounts late and deep**: nothing until the last few days, then 40-50% off.
- Never runs price tests, so the data has almost no normal price variation.

**Events:**
- **Dead stock**: 5 long-life products lose about 94% of their sales part way
  through the year (they went out of fashion). Big lots of them are still on the
  shelf.
- Several over-sized short-dated lots.

**What the report should show:** this is the shampoo case. A long list of
overstocked long-life items to *stop ordering*, early small discounts on the worst
ones (instead of the owner's last-minute 50%), stores to move stock to (there is
only one store, so donation instead), and "try a 5% test" steps because the
discount response is unknown. Highest waste of the five: about 6% of sales.

### 3. `discount-lover`: two stores that run promotions every week (Sana Qureshi)

**Data:** 2 stores (Andheri, Thane), 150 products (30% fresh), 10 months.

**Habits:**
- **Promotions every week**: about 22% of products in each store are on 10-30%
  off for a week, every week.
- Standard markdowns near expiry on top.

**Events:**
- **Pull-forward**: for stockable categories (staples, personal care, cleaning,
  beverages, baby care) shoppers stock up during a promotion and buy up to 30%
  less in the week after it. Some promotions look great in their own week but
  barely add sales over two weeks.
- The supplier misses about 3% of deliveries. Stockouts during promotions are
  common.

**What the report should show:** lots of price variation, so the discount response
is learned with high confidence. The report should flag promotions on
low-elasticity products (staples, OTC, baby care) that **lose profit**, and keep
the ones that pay.

### 4. `new-store`: store that opened three weeks ago (Arjun Nair)

**Data:** 1 store (Kochi), 80 products, **21 days**.

**Habits:**
- The opening order was a guess: each product got between 0.5x and 2.5x what it
  actually sells, so some items are badly overstocked and others ran out in days.
- Footfall is still growing: demand rose from about 50% to 100% over the three
  weeks.
- 6 products were added in the last week, with only a few days of sales.

**What the report should show:** mostly the "little data" level. Instead of
numbers it can't back up, the report gives *steps*: record every sale daily,
order small and often for fresh items, and wait for 8 weeks of history before
price tests. Order quantities come from the store's own first weeks and are
marked as estimates.

### 5. `fresh-corner`: small fresh-food shop with gaps in its records (Meena Iyer)

**Data:** 1 store (Jayanagar), 70 products (75% fresh: dairy, bakery, fruit and
vegetables, eggs and meat), 8 months.

**Habits:**
- **Under-orders**: buys only 75-95% of recent fresh sales. Little waste but
  **frequent stockouts**: lost sales are the real problem here.
- Never discounts.
- The supplier misses 6% of deliveries.

**Events:**
- **Closed for 5 days around Diwali**: no sales and no deliveries. Fresh stock on
  the shelf expires. The model must not learn "Diwali = no demand" for this store.
- **Records are behind**: the last 2 days of sales are not uploaded yet. The
  report should say the newest data is 2 days old.
- 2 products launched and 2 discontinued during the year.
- Loose items sold by weight (decimal quantities).

**What the report should show:** order quantities *above* what the owner usually
orders for fast fresh items, because stockouts cost more lost profit than the
little waste extra stock would cause. Waste is lowest of the five (about 0.5% of
sales), stockouts highest.

### 6. `town-kirana`: family kirana in a small town (Ramesh Agarwal), tier 3

**Data:** 1 store (Station Road, Sitapur, UP), 75 products, a year. A small shop:
about a third of a city supermarket's footfall.

**Habits:**
- Mostly staples, personal care and OTC; only a few fresh items (milk, bread, eggs,
  curd). No croissants, cheese, prawns or frozen kebabs: its customers don't buy them.
- The distributor's salesman comes **once a week**, so everything that isn't fresh
  is ordered weekly, a little generously (10-50% extra).
- **No markdowns**: prices stay as printed.
- The supplier misses about 7% of deliveries (more than in a city).
- Expired stock is cleared about 3 days after it expires.

**Small-town demand:**
- **Weekly haat on Wednesday**: about 35% more shoppers than a normal day.
- **Harvest months** (April-May after the rabi crop, October-November after kharif):
  farm income comes in and sales run about 15% higher.

**What the report should show:** weekly orders sized for a week of a small shop
(a few packs, not cartons), a bigger order before Wednesday, and few batch to-dos,
because a kirana carries little fresh food. Waste about 2% of what comes in.

### 7. `smart-bazaar`: two-store supermarket that follows FreshFlow (Kavita Joshi), tier 2

**Data:** 2 stores in Indore, MP (Vijay Nagar, and the smaller one in Rau on the
edge of town), 130 products (30% fresh), 10 months.

**Habits:**
- **Before FreshFlow** (the first 5½ months) the owner over-ordered by 15-60%, like
  many shops that fear empty shelves. Waste was about 7% of what came in.
- **From 26 Jul 2026 she orders what FreshFlow suggests**: the forecast for the
  days until the next delivery plus a buffer for a busy day (small for fresh food,
  bigger for long-life items), minus the stock that will still be good. The
  "forecast" here is the true demand with a forecast's usual error (about 10%).
- She clears expired stock the day after it expires.

**What following changed (generator output):**

| | Waste (of units received) | Product-days sold out |
|---|---|---|
| Before FreshFlow | 7.3% | 1.5% |
| Following FreshFlow | 3.7% | 1.9% |

**What the report should show:** a calm report: nothing to take off the shelf,
almost nothing to discount, the day's orders, a few donations and price ideas. The
inventory shows almost no expired stock and about 96% sold before expiry. This is
what the other owners' data would look like after a few months of following.

---

## Checking the system against the truth

`truth.json.gz` holds, per product and store, the true average demand for every
day, plus each product's real elasticity. `AIModel/replay.py` uses it to:

- check how close the learned discount response is to the real one, and
- replay the last months three ways (the owner's own habits, fixed shelf-life
  rules, and following the system's suggestions) on the same customers, and
  compare waste, stockouts and profit.

Re-running the generator with the same `--seed` and `--end` gives exactly the same
data.

### What following the suggestions changed

Last 91 days (8 Sep - 7 Dec 2026), data generated with `--end 2026-12-08`. "Owner"
is the owner's own habits, "rules" fixed shelf-life rules, "FreshFlow" the daily
suggestions followed. Unsold = left at expiry (wasted or donated), at cost.

| Store | | Unsold at expiry | Fill rate | Gross profit |
|---|---|---|---|---|
| bulk-buyer | owner | Rs 3,89,840 | 99.4% | Rs 4,82,658 |
| | rules | Rs 1,70,468 | 98.4% | Rs 11,11,496 |
| | **FreshFlow** | **Rs 87,770** | 97.8% | **Rs 12,14,814** |
| fresh-corner | owner | Rs 20,457 | 81.7% | Rs 6,45,407 |
| | rules | Rs 36,157 | 89.1% | Rs 6,40,710 |
| | **FreshFlow** | Rs 42,922 | 87.1% | **Rs 6,62,557** |
| discount-lover | owner | Rs 2,39,197 | 98.0% | Rs 31,19,331 |
| | rules | Rs 1,28,091 | 95.6% | Rs 32,54,435 |
| | **FreshFlow** | **Rs 98,218** | 94.1% | **Rs 33,43,956** |
| mega-mart | owner | Rs 7,59,964 | 97.9% | Rs 84,71,979 |
| | rules | Rs 3,90,487 | 96.4% | Rs 89,21,539 |
| | **FreshFlow** | **Rs 3,12,773** | 95.0% | **Rs 92,62,275** |

new-store has only 21 days of sales, too few for a 91-day replay (a 7-day one runs:
`--days 7`).

What it shows:
- **bulk-buyer**: stopping the month-sized orders and clearing risky lots early cuts
  stock left at expiry by about three quarters and more than doubles profit
  against the owner's habits.
- **fresh-corner**: the owner under-orders; FreshFlow orders more of the fast fresh
  items (fill rate 82% -> 87%), with a little more waste, for the best profit.
- **discount-lover**: least waste and best profit, but more lost sales than the
  owner. Known gap: after weeks of promotions shoppers buy less (they stocked up),
  which makes the full-price history look lower than demand without promotions;
  long-life fill rate is 95.5% against the owner's 99.7%.
- **mega-mart**: least waste and best profit (+Rs 7.9 lakh against the owner over 13
  weeks), again with more lost sales on fresh items.
- In all of them FreshFlow places more, smaller deliveries, and its fill rate is a
  few points below the owner's except at fresh-corner: it trades some stockouts
  for less waste, and comes out ahead on profit.

Fresh items (shelf life up to 3 days) are where it is hardest: thin margins and
one-day lives. Orders there aim to have stock on at least 3 days in 4. Aiming
higher for fresh items (85 in 100) was tried: fill rate rose 1-2 points, but
stock left at expiry rose by about 60% and profit fell in every store
(bulk-buyer Rs 12.15 -> 11.68 lakh, fresh-corner Rs 6.63 -> 6.48 lakh,
discount-lover Rs 33.4 -> 33.1 lakh), so it was left at 3 in 4. The replay does
not count shoppers lost for good after an empty shelf; an owner who thinks they
matter more can raise `MIN_SERVICE` in `AIModel/app/decisions.py`.

Things the replay found and the model now handles:
- days a product was marked down count at their full-price rate when the forecast
  sets its level (a shop that marks milk down every day sold 2-3x its normal rate);
- sold-out days are estimated as "at least this much" demand, not as low sales;
- festival effects come from the festival calendar and the product's name (sugar,
  ghee, sweets...) until the product's own sales have been through that festival.
