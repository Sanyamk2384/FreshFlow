"""Reading one account's data from MongoDB into the frames the model uses."""

from datetime import datetime, timedelta, timezone

import pandas as pd
from bson import ObjectId


async def load_sales_data(db, owner: ObjectId):
    """Daily sales per product-store, every batch, and product details for one account.
    The whole account is used for training even when one store is asked for:
    a model that sees every store learns more."""
    daily = await db["sales"].aggregate([
        {"$match": {"owner": owner}},
        {"$group": {
            "_id": {"p": "$productId", "s": "$storeId",
                    "d": {"$dateTrunc": {"date": "$date", "unit": "day"}}},
            "qty": {"$sum": "$quantitySold"},
            "revenue": {"$sum": "$totalAmount"},
            "discountQty": {"$sum": {"$multiply": ["$quantitySold", {"$ifNull": ["$discountAppliedPercentage", 0]}]}},
        }},
    ], allowDiskUse=True).to_list(length=None)
    if not daily:
        return None, None, None

    sales = pd.DataFrame({
        "productId": [str(r["_id"]["p"]) for r in daily],
        "storeId": [str(r["_id"]["s"]) for r in daily],
        "date": pd.to_datetime([r["_id"]["d"] for r in daily]).tz_localize(None).normalize(),
        "qty": [float(r["qty"]) for r in daily],
        "revenue": [float(r["revenue"]) for r in daily],
        "discount": [float(r["discountQty"]) / float(r["qty"]) if r["qty"] else 0.0 for r in daily],
    })

    batch_docs = await db["batches"].find(
        {"owner": owner},
        {"productId": 1, "storeId": 1, "initialQuantity": 1, "receivedDate": 1, "expirationDate": 1},
    ).to_list(length=None)
    batches = pd.DataFrame({
        "productId": [str(b["productId"]) for b in batch_docs],
        "storeId": [str(b["storeId"]) for b in batch_docs],
        "initial": [float(b["initialQuantity"]) for b in batch_docs],
        "received": pd.to_datetime([b["receivedDate"] for b in batch_docs]),
        "expiry": pd.to_datetime([b["expirationDate"] for b in batch_docs]),
        "order": [str(b["_id"]) for b in batch_docs],
    })
    if not batches.empty:
        for col in ("received", "expiry"):
            if getattr(batches[col].dt, "tz", None) is not None:
                batches[col] = batches[col].dt.tz_localize(None)

    product_docs = await db["products"].find(
        {"owner": owner},
        {"name": 1, "category": 1, "unit": 1, "shelfLife": 1, "sellingPrice": 1},
    ).to_list(length=None)
    products = pd.DataFrame({
        "productId": [str(p["_id"]) for p in product_docs],
        "name": [p.get("name") or "" for p in product_docs],
        "category": [p.get("category") for p in product_docs],
        "unit": [p.get("unit", "pcs") for p in product_docs],
        "shelfLife": [p.get("shelfLife") for p in product_docs],
        "sellingPrice": [float(p.get("sellingPrice") or 0) for p in product_docs],
    })
    return sales, batches, products



# Department of each category the app ships with (frontend/src/utils/categories.js).
DEPARTMENT_OF = {
    "Dairy": "Fresh", "Bakery": "Fresh", "Fruits & Vegetables": "Fresh", "Eggs & Meat": "Fresh",
    "Staples": "Packaged", "Snacks & Biscuits": "Packaged", "Beverages": "Packaged",
    "Breakfast & Spreads": "Packaged", "Frozen & Instant": "Packaged",
    "Personal Care": "Personal care", "Baby Care": "Personal care",
    "Household Cleaning": "Household", "Health & OTC": "Household",
}


def _day(value) -> "datetime.date":
    """Stored dates are UTC midnights; naive or aware, return the calendar day."""
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc)
    return value.date()


async def load_catalog(db, owner: ObjectId):
    """Products (with prices) and stores by id."""
    products = {}
    async for p in db["products"].find({"owner": owner}):
        category = p.get("category") or "Other"
        products[str(p["_id"])] = {
            "sku": p.get("sku"),
            "name": p.get("name"),
            "category": category,
            "department": DEPARTMENT_OF.get(category, "Packaged"),
            "unit": p.get("unit", "pcs"),
            "cost": float(p.get("costPrice") or 0),
            "price": float(p.get("sellingPrice") or 0),
            "shelfLife": float(p.get("shelfLife") or 30),
            "leadTimeDays": p.get("leadTimeDays"),
        }
    stores = {}
    async for s in db["stores"].find({"owner": owner}):
        stores[str(s["_id"])] = {"name": s.get("name"), "code": s.get("storeCode")}
    return products, stores


async def load_shelf(db, owner: ObjectId, today):
    """Batches with stock that are on the shelf or expired in the last 2 weeks, and
    every delivery of the last 120 days (for "your usual order")."""
    midnight = datetime(today.year, today.month, today.day)
    current = []
    async for b in db["batches"].find(
        {"owner": owner, "quantityRemaining": {"$gt": 0}, "expirationDate": {"$gte": midnight - timedelta(days=14)}},
        {"batchId": 1, "productId": 1, "storeId": 1, "quantityRemaining": 1, "initialQuantity": 1,
         "receivedDate": 1, "expirationDate": 1},
    ):
        current.append({
            "batchId": b["batchId"],
            "productId": str(b["productId"]),
            "storeId": str(b["storeId"]),
            "remaining": float(b["quantityRemaining"]),
            "initial": float(b.get("initialQuantity") or b["quantityRemaining"]),
            "received": _day(b["receivedDate"]),
            "expiry": _day(b["expirationDate"]),
        })
    receipts = {}
    async for b in db["batches"].find(
        {"owner": owner, "receivedDate": {"$gte": midnight - timedelta(days=120)}},
        {"productId": 1, "storeId": 1, "initialQuantity": 1, "receivedDate": 1, "expirationDate": 1, "batchId": 1},
    ):
        receipts.setdefault((str(b["productId"]), str(b["storeId"])), []).append({
            "batchId": b["batchId"],
            "initial": float(b["initialQuantity"]),
            "received": _day(b["receivedDate"]),
            "expiry": _day(b["expirationDate"]),
        })
    return current, receipts


async def load_expired_value(db, owner: ObjectId, products: dict, since, until):
    """Stock (at cost) of batches that expired with stock left in [since, until), by store.
    Stock the owner has written off (taken off the shelf) still counts."""
    out = {}
    async for b in db["batches"].find(
        {"owner": owner, "$or": [{"quantityRemaining": {"$gt": 0}}, {"writtenOffQuantity": {"$gt": 0}}],
         "expirationDate": {"$gte": datetime(since.year, since.month, since.day),
                            "$lt": datetime(until.year, until.month, until.day)}},
        {"productId": 1, "storeId": 1, "quantityRemaining": 1, "writtenOffQuantity": 1},
    ):
        cost = products.get(str(b["productId"]), {}).get("cost", 0)
        sid = str(b["storeId"])
        left = float(b["quantityRemaining"]) + float(b.get("writtenOffQuantity") or 0)
        out[sid] = out.get(sid, 0.0) + left * cost
    return out
