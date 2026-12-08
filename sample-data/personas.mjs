// The demo accounts generate.mjs builds. Each one is a different store owner with
// different habits and data problems, so the app can be shown (and tested) on the
// situations a real departmental store runs into. sample-data/PATTERNS.md explains
// every pattern in plain words; keep the two in step.
//
// Fields
//   tier              "metro" | "tier 2" | "tier 3" (city size, for the README)
//   stores            [{ code, name, location, size, mix }]  size scales demand, mix per category
//   clearExpiredDays  the owner takes expired stock off the shelf this many days after it
//                     expires (the loader writes it off; it still counts as waste)
//   town              small-town demand: marketDay (0 = Sunday) with marketBoost for the
//                     weekly haat, harvest { months (0 = Jan), boost } when farm income comes in
//   days              length of the history
//   pick              which products the store carries (see pickProducts in generate.mjs);
//                     exclude = names a small-town shop does not stock
//   habits            how the owner runs the store:
//     overOrder       [fresh, other] range of "order this much more than recent sales"
//     reviewScale     multiplies the normal days between orders
//     bulkReviewDays  if set, non-fresh items are ordered only every N days (big lots)
//     markdown        "standard" | "lateDeep" | "none"
//     priceTests      { everyDays, share, levels, lengthDays } short planned discounts
//     promos          { everyDays, share, levels, lengthDays } frequent promotions
//     pullForward     shoppers stock up during promos and buy less afterwards
//     missedDeliveries share of orders the supplier fails to bring
//     follows          { fromShare } from this share of the history on, the owner orders
//                      what FreshFlow suggests (forecast plus a buffer) instead of guessing
//   events            one-off things that happen in the year:
//     deadStock       products whose sales collapse part way through the year
//     launches        products first stocked part way through
//     discontinued    products the owner stops ordering
//     closure         the store shuts for some days around a festival
//     uploadLagDays   the newest days of sales are not uploaded yet
//     openingGuess    a new store guesses its first order (factor range)
//     rampUp          a new store's footfall grows from this share to 100%
//     riskLots        share of long-life products that get one over-sized, short-dated lot

export const PERSONAS = [
  {
    id: "mega-mart",
    tier: "metro",
    clearExpiredDays: 1,
    owner: "Riya Malhotra",
    email: "mega-mart@freshflow.demo",
    title: "Well-run 3-store chain",
    days: 365,
    stores: [
      { code: "MM-01", name: "FreshFlow Mega Mart", location: "Sector 18, Noida", size: 1.35, mix: {} },
      { code: "MM-02", name: "FreshFlow Family Store", location: "Rohini, Delhi", size: 1.0, mix: { "Baby Care": 1.3, Staples: 1.15 } },
      { code: "MM-03", name: "FreshFlow Express", location: "Near DU North Campus, Delhi", size: 0.7, mix: { "Snacks & Biscuits": 1.5, "Frozen & Instant": 1.6, Beverages: 1.4, "Baby Care": 0.3, Staples: 0.6 } },
    ],
    pick: { all: true },
    habits: {
      overOrder: [[1.0, 1.35], [1.0, 1.2]],
      reviewScale: 1,
      markdown: "standard",
      priceTests: { everyDays: 28, share: 0.08, levels: [5, 10, 15, 20], lengthDays: 7 },
      missedDeliveries: 0.02,
    },
    events: {
      launches: { count: 5, atShare: [0.55, 0.75] },
      discontinued: { count: 3, atShare: [0.8, 0.9] },
      riskLots: 0.05,
    },
  },
  {
    id: "bulk-buyer",
    tier: "metro",
    clearExpiredDays: 5,
    owner: "Harish Gupta",
    email: "bulk-buyer@freshflow.demo",
    title: "Single store that buys in bulk",
    days: 365,
    stores: [
      { code: "BB-01", name: "Gupta General Store", location: "Lajpat Nagar, Delhi", size: 0.9, mix: { Staples: 1.3, "Household Cleaning": 1.2 } },
    ],
    pick: { count: 120, freshShare: 0.15 },
    habits: {
      overOrder: [[1.2, 1.6], [1.6, 2.6]],
      reviewScale: 1,
      bulkReviewDays: 30,
      markdown: "lateDeep",
      missedDeliveries: 0.01,
    },
    events: {
      deadStock: { count: 5, atShare: [0.4, 0.6], to: 0.06 },
      riskLots: 0.08,
    },
  },
  {
    id: "discount-lover",
    tier: "metro",
    clearExpiredDays: 2,
    owner: "Sana Qureshi",
    email: "discount-lover@freshflow.demo",
    title: "Two stores that run promotions every week",
    days: 300,
    stores: [
      { code: "DL-01", name: "Value Bazaar Andheri", location: "Andheri West, Mumbai", size: 1.15, mix: { "Snacks & Biscuits": 1.2 } },
      { code: "DL-02", name: "Value Bazaar Thane", location: "Thane West, Mumbai", size: 0.85, mix: { Beverages: 1.2 } },
    ],
    pick: { count: 150, freshShare: 0.3 },
    habits: {
      overOrder: [[1.05, 1.4], [1.1, 1.35]],
      reviewScale: 1,
      markdown: "standard",
      promos: { everyDays: 7, share: 0.22, levels: [10, 15, 20, 25, 30], lengthDays: 7 },
      pullForward: true,
      missedDeliveries: 0.03,
    },
    events: { riskLots: 0.04 },
  },
  {
    id: "new-store",
    tier: "metro",
    clearExpiredDays: 1,
    owner: "Arjun Nair",
    email: "new-store@freshflow.demo",
    title: "Store that opened three weeks ago",
    days: 21,
    stores: [
      { code: "NS-01", name: "Daily Needs Kochi", location: "Kakkanad, Kochi", size: 0.8, mix: {} },
    ],
    pick: { count: 80, freshShare: 0.35 },
    habits: {
      overOrder: [[1.0, 1.3], [1.0, 1.3]],
      reviewScale: 1,
      markdown: "standard",
      missedDeliveries: 0.03,
    },
    events: {
      openingGuess: [0.5, 2.5],
      rampUp: 0.5,
      launches: { count: 6, atShare: [0.6, 0.8] },
    },
  },
  {
    id: "fresh-corner",
    tier: "metro",
    clearExpiredDays: 1,
    owner: "Meena Iyer",
    email: "fresh-corner@freshflow.demo",
    title: "Small fresh-food shop with gaps in its records",
    days: 240,
    stores: [
      { code: "FC-01", name: "Fresh Corner", location: "Jayanagar, Bengaluru", size: 0.75, mix: { "Fruits & Vegetables": 1.4, Dairy: 1.2 } },
    ],
    pick: { count: 70, freshShare: 0.75 },
    habits: {
      overOrder: [[0.75, 0.95], [0.9, 1.1]],
      reviewScale: 1,
      markdown: "none",
      missedDeliveries: 0.06,
    },
    events: {
      closure: { festival: "Diwali", daysBefore: 1, length: 5 },
      launches: { count: 2, atShare: [0.5, 0.7] },
      discontinued: { count: 2, atShare: [0.6, 0.8] },
      uploadLagDays: 2,
    },
  },
  {
    id: "town-kirana",
    tier: "tier 3",
    clearExpiredDays: 3,
    owner: "Ramesh Agarwal",
    email: "town-kirana@freshflow.demo",
    title: "Family kirana in a small town",
    days: 365,
    stores: [
      {
        code: "TK-01",
        name: "Shree Balaji Kirana",
        location: "Station Road, Sitapur (UP)",
        size: 0.45,
        mix: { Staples: 1.5, "Frozen & Instant": 0.3, "Breakfast & Spreads": 0.5, Beverages: 0.8, "Baby Care": 0.7, "Health & OTC": 1.2 },
      },
    ],
    pick: {
      count: 75,
      freshShare: 0.15,
      exclude: /croissant|mozzarella|greek|prawn|muffin|cheese|sausage|kebab|filter coffee|mushroom|cake|kulcha|broccoli|avocado|kiwi/i,
    },
    habits: {
      overOrder: [[1.0, 1.25], [1.1, 1.5]],
      reviewScale: 1,
      bulkReviewDays: 7, // the distributor's salesman comes once a week
      markdown: "none",
      missedDeliveries: 0.07,
    },
    town: { marketDay: 3, marketBoost: 1.35, harvest: { months: [3, 4, 9, 10], boost: 1.15 } },
    events: { riskLots: 0.03 },
  },
  {
    id: "smart-bazaar",
    tier: "tier 2",
    clearExpiredDays: 1,
    owner: "Kavita Joshi",
    email: "smart-bazaar@freshflow.demo",
    title: "Two-store supermarket that follows FreshFlow",
    days: 300,
    stores: [
      { code: "SB-01", name: "Apna Bazaar Vijay Nagar", location: "Vijay Nagar, Indore (MP)", size: 0.8, mix: { Staples: 1.2, "Snacks & Biscuits": 1.2 } },
      { code: "SB-02", name: "Apna Bazaar Rau", location: "Rau, Indore (MP)", size: 0.55, mix: { Staples: 1.4, "Frozen & Instant": 0.5, "Personal Care": 1.1 } },
    ],
    pick: { count: 130, freshShare: 0.3, exclude: /prawn|mozzarella|greek|croissant/i },
    habits: {
      overOrder: [[1.15, 1.5], [1.2, 1.6]], // before FreshFlow
      reviewScale: 1,
      markdown: "standard",
      missedDeliveries: 0.03,
      follows: { fromShare: 0.55 }, // uses FreshFlow's orders for the last ~4.5 months
    },
    town: { harvest: { months: [3, 9, 10], boost: 1.08 } },
    events: { launches: { count: 3, atShare: [0.6, 0.8] }, riskLots: 0.04 },
  },
];

// True response to a discount, by category: sales multiply by (1 - d)^-e where d is
// the discount share and e the product's elasticity, drawn from this range. Hidden
// from the app; the model has to learn it from sales. Written to truth.json.gz.
export const ELASTICITY = {
  Dairy: [1.0, 2.2],
  Bakery: [1.5, 2.6],
  "Fruits & Vegetables": [1.3, 2.4],
  "Eggs & Meat": [1.0, 2.0],
  Staples: [0.6, 1.5],
  "Snacks & Biscuits": [2.0, 3.8],
  Beverages: [1.8, 3.4],
  "Breakfast & Spreads": [1.5, 2.8],
  "Frozen & Instant": [1.8, 3.2],
  "Personal Care": [1.5, 4.5],
  "Baby Care": [0.6, 1.5],
  "Household Cleaning": [1.2, 2.8],
  "Health & OTC": [0.4, 1.1],
};

// Categories shoppers stock up on when they are on offer (pull-forward).
export const STOCKPILE = new Set(["Staples", "Personal Care", "Household Cleaning", "Beverages", "Baby Care"]);
