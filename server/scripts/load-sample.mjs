// Loads the generated demo accounts (sample-data/users/<id>/) into the database the
// server's .env points at, through the same import code the upload screen uses,
// and records each file in the account's upload history.
//
//   node scripts/load-sample.mjs                         # every account in sample-data/users
//   node scripts/load-sample.mjs --persona bulk-buyer    # one account
//   node scripts/load-sample.mjs --password secret123    # password for the demo logins
//   node scripts/load-sample.mjs --replace               # wipe an existing demo account first
//
// Log in afterwards as <id>@freshflow.demo (e.g. bulk-buyer@freshflow.demo).
// Generate the data first: node ../sample-data/generate.mjs

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import bcrypt from "bcryptjs";
import mongoose from "mongoose";
import { connectDB } from "../src/config/db.config.js";
import { User } from "../src/models/User.model.js";
import { Store } from "../src/models/Store.model.js";
import { Product } from "../src/models/Product.model.js";
import { Batch } from "../src/models/Batch.model.js";
import { Sale } from "../src/models/Sale.model.js";
import { Upload } from "../src/models/Upload.model.js";
import { runTrackedUpload } from "../src/services/upload.service.js";
import { parseInventoryCsv, parseProductData, parseSalesCsv, parseStoreData } from "../src/utils/csvParser.js";
import { saveStoreBatch } from "../src/services/store.service.js";
import { saveProductBatch } from "../src/services/product.service.js";
import { saveInventoryBatch, writeOffExpiredBefore, writeOffOrderOnly } from "../src/services/inventory.service.js";
import { saveSalesBatch } from "../src/services/salesService.js";
import { PERSONAS } from "../../sample-data/personas.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const usersDir = path.join(here, "..", "..", "sample-data", "users");

const argv = process.argv.slice(2);
const flag = (name) => argv.includes(`--${name}`);
const value = (name) => {
  const i = argv.indexOf(`--${name}`);
  return i >= 0 ? argv[i + 1] : undefined;
};
const only = value("persona");
const password = value("password") || "freshflow-demo";
const replace = flag("replace");

const OWNED = [Store, Product, Batch, Sale, Upload];
// Collections the AI service and reports write (no mongoose model on this side).
const OWNED_RAW = ["predictionreports", "discountriskreports", "inventoryanalysisreports", "dailyreports", "suggestions", "modelstates"];

const importFile = async (user, type, file, parse, save) => {
  const started = Date.now();
  const result = await runTrackedUpload({
    type,
    user,
    file: { originalname: path.basename(file), buffer: fs.readFileSync(file) },
    parse,
    save,
  });
  const skipped = result.totalSkipped ? `, ${result.totalSkipped} skipped` : "";
  console.log(`    ${path.basename(file).padEnd(28)} ${String(result.totalProcessed).padStart(7)} rows${skipped}  ${((Date.now() - started) / 1000).toFixed(1)}s`);
  if (result.totalSkipped) console.log("      first problems:", JSON.stringify(result.skippedRows.slice(0, 3)));
};

const csvFiles = (folder) =>
  fs.existsSync(folder) ? fs.readdirSync(folder).filter((f) => f.endsWith(".csv")).sort().map((f) => path.join(folder, f)) : [];

const loadPersona = async (persona) => {
  const folder = path.join(usersDir, persona.id);
  if (!fs.existsSync(path.join(folder, "products.csv"))) {
    console.log(`- ${persona.id}: no generated data in ${folder}, skipped (run sample-data/generate.mjs)`);
    return;
  }
  console.log(`\n${persona.id} (${persona.email})`);

  let user = await User.findOne({ email: persona.email });
  if (user && !replace) {
    console.log("  account already exists - skipped (use --replace to load it again)");
    return;
  }
  if (user) {
    const owner = user._id;
    await Promise.all([
      ...OWNED.map((model) => model.deleteMany({ owner })),
      ...OWNED_RAW.map((name) => mongoose.connection.db.collection(name).deleteMany({ owner })),
    ]);
    console.log("  cleared the existing account's data");
  } else {
    user = await User.create({
      name: persona.owner,
      email: persona.email,
      passwordHash: await bcrypt.hash(password, 10),
    });
  }
  const actor = { id: user._id, email: user.email };

  await importFile(actor, "stores", path.join(folder, "stores.csv"), parseStoreData, saveStoreBatch);
  await importFile(actor, "products", path.join(folder, "products.csv"), parseProductData, saveProductBatch);
  for (const file of csvFiles(path.join(folder, "inventory"))) {
    await importFile(actor, "inventory", file, parseInventoryCsv, saveInventoryBatch);
  }
  for (const file of csvFiles(path.join(folder, "sales"))) {
    await importFile(actor, "sales", file, (buffer, onBatch, options) => parseSalesCsv(buffer, `load-${Date.now()}`, onBatch, options), saveSalesBatch);
  }

  // The owner has been taking expired stock off the shelf (clearExpiredDays after it
  // expired), and very fresh leftovers are thrown out the day they expire. Written-off
  // stock still counts as waste.
  const latest = await Batch.findOne({ owner: user._id }).sort({ receivedDate: -1 }).select("receivedDate").lean();
  if (latest) {
    const today = latest.receivedDate; // the data's "today"
    const cleared = await writeOffExpiredBefore(user._id, new Date(today.getTime() - (persona.clearExpiredDays ?? 1) * 86_400_000));
    const fresh = await writeOffOrderOnly(user._id, today);
    console.log(`    expired stock taken off the shelf: ${cleared.batches + fresh.batches} batches`);
  }
};

try {
  await connectDB();
  const chosen = PERSONAS.filter((p) => !only || p.id === only);
  if (!chosen.length) throw new Error(`Unknown --persona ${only}`);
  for (const persona of chosen) await loadPersona(persona);
  console.log(`\nDone. Demo logins use the password "${password}".`);
} catch (error) {
  console.error(error);
  process.exitCode = 1;
} finally {
  await mongoose.disconnect();
}
