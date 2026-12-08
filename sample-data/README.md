# Sample data

Seven demo store accounts, each with a year (or less) of stores, products,
deliveries and daily sales. Who they are, how their customers behave and what each
one's report should show is in [PATTERNS.md](PATTERNS.md).

| Account (login) | Owner | Stores | Products | History | What makes it hard |
|---|---|---|---|---|---|
| `mega-mart@freshflow.demo` | Riya Malhotra | 3 | 266 | 365 days | Large; runs price tests; new and discontinued products |
| `bulk-buyer@freshflow.demo` | Harish Gupta | 1 | 120 | 365 days | Buys a month of stock at once; deep last-day markdowns; dead stock |
| `discount-lover@freshflow.demo` | Sana Qureshi | 2 | 150 | 300 days | Promotions every week; shoppers stock up then buy less |
| `new-store@freshflow.demo` | Arjun Nair | 1 | 80 | 21 days | Too little history; opening orders were guesses |
| `fresh-corner@freshflow.demo` | Meena Iyer | 1 | 70 | 240 days | Mostly fresh; under-orders; missed deliveries; closed for Diwali; uploads 2 days late |
| `town-kirana@freshflow.demo` | Ramesh Agarwal | 1 (Sitapur, tier 3) | 75 | 365 days | Small shop; weekly distributor orders; haat day and harvest months; no markdowns |
| `smart-bazaar@freshflow.demo` | Kavita Joshi | 2 (Indore, tier 2) | 130 | 300 days | Over-ordered, then **follows FreshFlow** from 26 Jul: waste halves |

Every demo login uses the password `freshflow-demo` unless you load them with
another one.

## Make the data

```
node sample-data/generate.mjs                       # all seven accounts, ending today
node sample-data/generate.mjs --persona bulk-buyer  # one account
node sample-data/generate.mjs --end 2026-12-08      # a fixed end date (the same data every time)
node sample-data/generate.mjs --seed 7              # different random customers
```

Files go to `sample-data/users/<id>/`. The last day is "today": stock is in, no
sales yet.

## Load it into the app

With the database the server's `.env` points at:

```
cd server
node scripts/load-sample.mjs                        # create every account that is not there yet
node scripts/load-sample.mjs --persona fresh-corner # one account
node scripts/load-sample.mjs --replace              # wipe the demo accounts' data and load again
node scripts/load-sample.mjs --password secret123   # another password for the demo logins
```

The loader goes through the same import code as the upload screen, in the order
the screen needs: stores, products, inventory (deliveries), then sales month by
month. Each file shows in the account's upload history. Loading all seven takes
a few minutes. Afterwards the loader writes off expired stock the way each owner
clears their shelves (see PATTERNS.md); it still counts as waste.

To upload by hand instead, use the same order on the Upload screen, from the
account's folder: `stores.csv`, `products.csv`, every file in `inventory/`, then
every file in `sales/`, oldest month first.

`inventory-with-unknown-sku.csv` is a small broken file for trying the upload
screen's error report (its SKU is not in any catalogue).

## Check the system against the truth

`truth.json.gz` is never uploaded. It holds what really drove each account's data
(true daily demand, each product's hidden discount response, the owner's habits).
`AIModel/replay.py` replays the last weeks three ways on the same customers and
compares them:

```
cd AIModel
.venv/Scripts/python replay.py --persona bulk-buyer             # last 91 days
.venv/Scripts/python replay.py --persona mega-mart --products 80  # a random subset, faster
```

Results are printed and saved to `AIModel/replay-results/<id>.json`. The latest
numbers are in [PATTERNS.md](PATTERNS.md#what-following-the-suggestions-changed).
