export const errorHandler = (err, req, res, next) => {
  if (res.headersSent) {
    return next(err);
  }

  const status =
    err.code === "LIMIT_FILE_SIZE"
      ? 413
      : err.code === 11000
        ? 409
        : err.name === "ValidationError" || err.name === "CastError"
          ? 400
          : Number.isInteger(err.status) && err.status >= 400 && err.status < 600
            ? err.status
            : 500;
  console.error("Request error:", err);
  res.status(status).json({
    success: false,
    message:
      status === 500 ? "Internal server error" : err.code === 11000 ? duplicateMessage(err) : err.message,
  });
};

// "E11000 duplicate key error collection: ... dup key: { owner: ..., storeCode: "ST-001" }"
// -> "storeCode ST-001 already exists. Nothing from this file was saved..."
const duplicateMessage = (err) => {
  // Bulk inserts don't set keyValue; read the clashing values from the message.
  const fromText = [...String(err.message).matchAll(/(\w+): "([^"]*)"/g)].map((m) => [m[1], m[2]]);
  const fields = (err.keyValue ? Object.entries(err.keyValue) : fromText).filter(([key]) => key !== "owner");
  const what = fields.length ? fields.map(([key, value]) => `${key} ${value}`).join(", ") : "This record";
  return `${what} already exists. This file may have been uploaded before.`;
};

export const notFound = (req, res) => {
  res.status(404).json({
    success: false,
    message: "Route Not Found",
  });
};
