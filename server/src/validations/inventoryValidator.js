import { parseQuantity } from "../utils/quantity.js";

const toTrimmedString = (value) => (value == null ? "" : String(value).trim());
const parseDate = (value) =>
  value == null || toTrimmedString(value) === "" ? new Date(Number.NaN) : new Date(value);

export const validateInventoryRow = (row = {}) => {
  row ??= {};
  const errors = [];
  const batchId = toTrimmedString(row.batch_id);
  const sku = toTrimmedString(row.sku);
  const storeCode = toTrimmedString(row.store_code);
  const quantityRemaining = parseQuantity(row.quantity_current);
  const initialQuantity = parseQuantity(row.quantity_received);
  const expirationDate = parseDate(row.expiry_date);
  const receivedDate = parseDate(row.received_date);

  if (!batchId) errors.push("Invalid batch_id");
  if (!sku) errors.push("Invalid sku");
  if (!storeCode) errors.push("Invalid store_code");
  if (Number.isNaN(quantityRemaining))
    errors.push("Invalid quantity_current");
  if (Number.isNaN(initialQuantity))
    errors.push("Invalid quantity_received");
  if (quantityRemaining > initialQuantity)
    errors.push("quantity_current cannot exceed quantity_received");
  if (Number.isNaN(expirationDate.getTime())) errors.push("Invalid expiry_date");
  if (Number.isNaN(receivedDate.getTime())) errors.push("Invalid received_date");

  return {
    isValid: errors.length === 0,
    errors,
    data: {
      batchId,
      sku,
      storeCode,
      quantityRemaining,
      initialQuantity,
      expirationDate,
      receivedDate,
    },
  };
};
