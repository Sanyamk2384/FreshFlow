# Roadmap and product notes

Ideas agreed on, with the reasoning behind them. Newest discussion: 2026-12-07
(sections 2 and 3 are now built as the daily report; see below).

**Project motto:** reduce the destruction of goods that expire unsold, so that
what can't be sold is donated to people in need instead of thrown away.

Status legend: **Built** · **Planned** (agreed, next up) · **Later** · **Parked**
(kept in mind on purpose, not being built yet).

---

## 1. One system for every business that sells expiring goods — Planned

The app should work for any business whose stock has an expiry date or shelf
life: supermarkets, kirana stores, bakeries, dairies, restaurants and cloud
kitchens (ingredients), distributors and warehouses, pharmacies, cosmetics,
pet food. The core already fits — *item, batch, expiry date, location, sale* —
but some parts are still shaped around a grocery store.

**What would change**

- **Business type at sign-up** (grocery, bakery, restaurant, pharmacy, ...)
  loads sensible defaults: product groups, shelf-life groups, units and
  discount steps. Every default stays editable per account.
- **Units:** today only `pcs`, `kg`, `g`, `pack` are allowed
  (`server/src/models/Product.model.js`). Add `l`, `ml`, `box`, `strip`,
  `dozen`, `tray`, and let accounts add their own.
- **Words follow the business:** "Store" can read as outlet, branch, kitchen
  or warehouse.
- **Expiry type per product:** *use by* (a safety date — never sell or donate
  after it) vs *best before* (a quality date). This decides what may be
  discounted or donated, and when.
- **Rules per product group:** some goods may never be donated or discounted
  below a floor (for example medicines, baby food, alcohol). Each group
  carries flags such as `canDonate` and `minPrice`.

**View:** keep one generic core and put the differences between businesses
into presets and settings, not separate code paths. A separate app per
industry would be far more work for the same value.

---

## 2. Pricing and discount intelligence — Built (2026-12-08)

Built as the daily report (`AIModel/app/daily_report.py`, the Daily report page
and its PDF), differently from the plan below in three ways, decided 2026-12-07:

- **Suggestions only.** Nothing changes a price; the owner marks each suggestion
  Done or Skipped, and later reports check how it turned out.
- **No fixed discount steps per group.** Each product's response to discounts is
  learned from its own sales (shrunk towards its category while there is little
  data, `elasticity.py`), and a batch's discount is the one that earns the most
  once the chance of it expiring unsold is played out over many possible futures
  (`decisions.py`). Clearance below cost falls out of the same sum. Everyday prices
  stay at least 10% above cost; small one-week price tests are suggested where
  the response is not known yet.
- **Data first.** With under 8 weeks of sales the report gives data steps instead
  of price suggestions.

How well it does, replayed on the demo stores: `sample-data/PATTERNS.md`.
The plan as first written:

**Problem today:** sales store a discount %, but the forecasting model never
reads it (`AIModel/app/app.py` only loads product, quantity, amount and date).
Discount suggestions are fixed tiers (15 / 30 / 50 / 100 %) based only on a
risk factor (`server/src/services/riskReport.service.js`), the same for milk
and for long-life packaged goods. The app never checks whether a past discount
worked.

### Phase 1 — Capture the right data
- Every sale records the **list price** (MRP), the **price actually paid** and
  the **discount %** (calculated if only two of the three are in the file).
  The column matching screen already maps a billing system's columns to these.
- Every sale records **days left before expiry** when it was sold, filled in
  automatically from the batch the sale was taken from (first-expiry-first-out
  allocation already knows this).
- **Waste records:** when a batch expires with stock left, log how many units
  were thrown away (or donated, see section 3). Without this the system can't
  tell whether discounting reduced waste.
- The sample data generator includes realistic discounted sales and waste, so
  the learning can be demonstrated.

### Phase 2 — Shelf-life groups with their own discount steps

| Group | Examples | Main risk | Approach |
|---|---|---|---|
| Very short (≤ 3 days) | bread, leafy greens | waste within days | steep steps close to expiry (e.g. 0 → 20 → 40–50 % on the last day); price may go **below cost**, because unsold stock is worth ₹0 |
| Short (4–14 days) | milk, paneer, eggs, yogurt | waste if demand slows | start 2–3 days before expiry, increase daily |
| Medium (15–90 days) | butter, cheese | overstock | gentle discounts only if stock won't clear in time; bundles |
| Long (> 90 days) | ghee, packaged goods | money tied up, not spoilage | rarely discount and **never below cost**; fix with smaller reorders |

Short-life goods are where discounts matter *most*, but they have to be
timed in days or hours. Long-life goods rarely need waste discounts at all.
The steps are editable per account in Settings, and the risk report uses the
item's group instead of one rule for everything.

### Phase 3 — Learn from past discounts
For every discount, measure:
- **Lift:** how much faster the item sold during the discount than normally
  (e.g. "milk sells 2.3× faster at 20 % off with 1 day left").
- **Sell-through:** the share of a discounted batch sold before expiry.
- **Recovered value:** money from discounted sales vs the cost of the stock
  that was still wasted.

These are learned per product group and shelf-life group, so new products
borrow from similar ones. The recommendation becomes *"the smallest discount
that, judging by past results, clears this batch before expiry while earning
the most"*. Discount % and days-to-expiry also become inputs to the
forecasting model.

**Honest limit:** the system can only learn from discounts that actually
happened. New accounts start on the Phase 2 rules and switch to learned
recommendations once enough discounted sales exist (a few weeks per group).
The dashboard should say which one a suggestion is based on.

---

## 3. "Donate soon" list on the dashboard — Built (2026-12-08), in the daily report

Donations are suggested inside the report, before expiry only: folded into a
discount line ("donate what is left by 08 Dec") when a discount clears most of a
batch, or on their own when no discount pays. Raw meat and fish are never
suggested for donation. Outcomes come from the owner's Done / Skipped and from
the sales and batches after it. Not built: the per-account lead-time setting and
`canDonate` per group.

The plan as first written:

When the sales history shows that discounting **isn't moving** a batch, stop
recommending deeper discounts and flag it for donation while it is still safe
to donate.

**Each batch moves through these states**

1. **Normal**
2. **Discount suggested:** the forecast says it won't sell out before expiry.
3. **Discount isn't working:** a discount was applied, but at the current
   sales rate the batch still won't clear (lift below a threshold, or
   projected unsold quantity above X).
4. **Donate before expiry:** shown in a dashboard list with item, location,
   quantity, value, days left and the reason (e.g. "20 % off for 2 days, sales
   up only 1.1×").
5. **Outcome recorded:** *Sold*, *Donated* or *Wasted*. The user marks it, and
   it feeds back into the metrics.

**Timing matters:** the item must be flagged early enough for someone to
collect it, so the list is flagged 1–2 days *before* the use-by date, not on
the day. The lead time is a per-account setting. Items whose group is marked
`canDonate: false` (section 1) never appear.

**Metrics to show:** units and value saved from waste (sold at a discount +
donated), waste rate over time, and the share of at-risk stock that was
rescued. These measure the project's motto directly.

This version stays **inside the business** (a list and a record). It doesn't
contact anyone outside, so it's safe to build now.

---

## 4. Donation network connecting businesses and people in need — Parked

The original idea: a dashboard that connects businesses with surplus goods to
NGOs, food banks, shelters or people in need, so items flagged in section 3
are actually collected and used.

**Why it is parked:** it is a large feature on its own, and handing surplus
directly to the public can affect the brand image of the products (and of the
business donating them).

**Views to keep in mind when it is picked up**

- **Donate through registered organisations, not directly to the public, at
  first.** NGOs and food banks handle distribution, and the business's brand
  appears only where it chooses. That addresses most of the brand-image
  concern, and most businesses already trust this arrangement.
- **Food-safety rules and liability come first.** Many countries regulate
  donating surplus food, and in India FSSAI has rules and programmes for
  surplus food distribution. Check the current rules for each market before
  building. In general: only goods within their *use-by* date, stored
  correctly, with batch and expiry information passed on to the receiver. A
  donation record (what, when, to whom, condition) also protects the business.
- **Cold chain and pickup time** decide what is realistic. Chilled goods need
  quick, refrigerated collection; that's why section 3 flags items early.
- **Category restrictions:** medicines, baby formula and similar goods often
  can't be donated, or need special handling (the `canDonate` flag).
- **Opt-in and control for the business:** which items, which partners,
  whether its name is shown. Some businesses will want donation to be
  anonymous.
- **Possible order:** (1) section 3 internal list + "mark as donated" →
  (2) export or share a pickup list with a partner NGO → (3) partner accounts
  that can see and claim offers → (4) a public or customer-facing side only
  if the brand question has been settled.
- **The brand image can be positive too:** published waste-reduction and
  donation numbers ("1,200 kg of food rescued this month") are something
  businesses can choose to show, which can turn the concern into a selling
  point.
