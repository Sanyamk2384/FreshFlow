// Categories of a general departmental store. Every item carries an expiry date;
// fresh items expire in days, packaged in months, personal/household in years.
// Kept in step with sample-data/catalog.mjs and the AI model's DEPARTMENTS map.
export const DEPARTMENTS = {
  Fresh: ["Dairy", "Bakery", "Fruits & Vegetables", "Eggs & Meat"],
  Packaged: ["Staples", "Snacks & Biscuits", "Beverages", "Breakfast & Spreads", "Frozen & Instant"],
  "Personal care": ["Personal Care", "Baby Care"],
  Household: ["Household Cleaning", "Health & OTC"],
};

export const DEPARTMENT_CATEGORIES = Object.values(DEPARTMENTS).flat();
