(() => {
  const STORAGE_KEY = "richcom.myShop.printer";
  const BT_SERVICES = [
    "000018f0-0000-1000-8000-00805f9b34fb",
    "0000ff00-0000-1000-8000-00805f9b34fb",
    "0000ffe0-0000-1000-8000-00805f9b34fb",
    "49535343-fe7d-4ae5-8fa9-9fafd205e455",
    "e7810a71-73ae-499d-8c15-faa9aef0c3f2",
  ];
  const CHANNEL_META = {
    bluetooth: { label: "Bluetooth", icon: "bluetooth" },
    usb: { label: "USB", icon: "usb" },
    wifi: { label: "Wi‑Fi", icon: "wifi" },
  };

  const textEncoder = new TextEncoder();

  const withTimeout = (promise, ms, message) => {
    let timer = null;
    return Promise.race([
      Promise.resolve(promise).finally(() => {
        if (timer) window.clearTimeout(timer);
      }),
      new Promise((_, reject) => {
        timer = window.setTimeout(() => {
          reject(new Error(message || `Timed out after ${ms}ms.`));
        }, ms);
      }),
    ]);
  };

  const getReceiptPrintStyle = (override = null) => {
    const root = document.querySelector("[data-shop-cart]");
    const ds = root?.dataset || {};
    const ov = override && typeof override === "object" ? override : {};
    const paperMm =
      ov.paper_width === "58" || ov.paper_width === "80"
        ? ov.paper_width
        : ds.posReceiptWidth === "58"
          ? "58"
          : "80";
    // Prefer explicit size key from settings (avoids broken data-*-80 dataset keys).
    const sizeKeyRaw = String(ov.size || ds.posReceiptFontSize || "medium").toLowerCase();
    const sizeKey = ["small", "medium", "large", "xlarge"].includes(sizeKeyRaw)
      ? sizeKeyRaw
      : "medium";
    const pxMap = {
      small: { "80": "10px", "58": "8.5px" },
      medium: { "80": "11.5px", "58": "9.5px" },
      large: { "80": "13px", "58": "11px" },
      xlarge: { "80": "14.5px", "58": "12px" },
    };
    const fontSize =
      ov[`size_px_${paperMm}`] ||
      (paperMm === "58"
        ? ds.posReceiptFontPx58 || pxMap[sizeKey]["58"]
        : ds.posReceiptFontPx80 || pxMap[sizeKey]["80"]);
    const weightKeyRaw = String(
      ov.weight || ds.posReceiptFontWeight || "regular"
    ).toLowerCase();
    const weightKey = ["regular", "medium", "bold", "extrabold"].includes(weightKeyRaw)
      ? weightKeyRaw
      : "regular";
    const weightCssMap = {
      regular: "400",
      medium: "600",
      bold: "700",
      extrabold: "800",
    };
    const fontWeight =
      ov.weight_css || ds.posReceiptFontWeightCss || weightCssMap[weightKey];
    const weightNum = Number(fontWeight) || 400;
    // GS ! n — width in high nibble, height in low nibble (0=1x, 1=2x).
    const escPosMagnification =
      sizeKey === "xlarge" ? 0x11 : sizeKey === "large" ? 0x01 : 0x00;
    return {
      paperMm,
      paperWidth: `${paperMm}mm`,
      fontSize,
      fontWeight,
      sizeKey,
      weightKey,
      bold: weightNum >= 600,
      doubleStrike: weightKey === "extrabold" || weightNum >= 800,
      qrSize: paperMm === "58" ? "28mm" : "32mm",
      headingSize:
        paperMm === "58" ? `calc(${fontSize} + 1px)` : `calc(${fontSize} + 2px)`,
      escPosMagnification,
    };
  };

  const encodeEscPosQr = (payload) => {
    const data = textEncoder.encode(String(payload || ""));
    if (!data.length) return [];
    const chunks = [];
    // Model 2
    chunks.push(new Uint8Array([0x1d, 0x28, 0x6b, 0x04, 0x00, 0x31, 0x41, 0x32, 0x00]));
    // Module size
    chunks.push(new Uint8Array([0x1d, 0x28, 0x6b, 0x03, 0x00, 0x31, 0x43, 0x06]));
    // Error correction M
    chunks.push(new Uint8Array([0x1d, 0x28, 0x6b, 0x03, 0x00, 0x31, 0x45, 0x31]));
    // Store data
    const storeLen = data.length + 3;
    const pL = storeLen & 0xff;
    const pH = (storeLen >> 8) & 0xff;
    const store = new Uint8Array(8 + data.length);
    store.set([0x1d, 0x28, 0x6b, pL, pH, 0x31, 0x50, 0x30], 0);
    store.set(data, 8);
    chunks.push(store);
    // Print
    chunks.push(new Uint8Array([0x1d, 0x28, 0x6b, 0x03, 0x00, 0x31, 0x51, 0x30]));
    return chunks;
  };

  const loadImageFromDataUrl = (dataUrl) =>
    new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error("Could not load QR image."));
      img.src = dataUrl;
    });

  /** Raster QR via GS v 0 — works on printers that ignore native QR commands. */
  const encodeEscPosRasterQr = async (dataUrl, paperMm = "80") => {
    const src = String(dataUrl || "");
    if (!src.startsWith("data:image")) return [];
    try {
      const img = await loadImageFromDataUrl(src);
      const targetPx = paperMm === "58" ? 184 : 240;
      const scale = targetPx / Math.max(img.width, 1);
      const width = Math.max(8, Math.floor(img.width * scale));
      const height = Math.max(8, Math.floor(img.height * scale));
      const bytesPerRow = Math.ceil(width / 8);
      const canvas = document.createElement("canvas");
      canvas.width = bytesPerRow * 8;
      canvas.height = height;
      const ctx = canvas.getContext("2d", { willReadFrequently: true });
      if (!ctx) return [];
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.imageSmoothingEnabled = false;
      ctx.drawImage(img, 0, 0, width, height);
      const { data } = ctx.getImageData(0, 0, canvas.width, canvas.height);
      const raster = new Uint8Array(bytesPerRow * height);
      for (let y = 0; y < height; y += 1) {
        for (let x = 0; x < canvas.width; x += 1) {
          const i = (y * canvas.width + x) * 4;
          const lum = data[i] * 0.299 + data[i + 1] * 0.587 + data[i + 2] * 0.114;
          if (lum < 128) {
            raster[y * bytesPerRow + (x >> 3)] |= 0x80 >> (x & 7);
          }
        }
      }
      const header = new Uint8Array(8);
      header.set([
        0x1d,
        0x76,
        0x30,
        0x00,
        bytesPerRow & 0xff,
        (bytesPerRow >> 8) & 0xff,
        height & 0xff,
        (height >> 8) & 0xff,
      ]);
      const out = new Uint8Array(header.length + raster.length);
      out.set(header, 0);
      out.set(raster, header.length);
      return [out];
    } catch (_) {
      return [];
    }
  };

  const concatChunks = (chunks) => {
    let total = 0;
    for (const part of chunks) total += part.length;
    const out = new Uint8Array(total);
    let offset = 0;
    for (const part of chunks) {
      out.set(part, offset);
      offset += part.length;
    }
    return out;
  };

  const splitMaintainerFromText = (text, ticket = null) => {
    const maintainer = String(ticket?.maintainer || "").trim();
    let body = String(text || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
    if (!maintainer) {
      return { body, maintainer: "" };
    }
    const lines = body.split("\n");
    const kept = [];
    let found = false;
    for (const line of lines) {
      if (!found && line.trim() === maintainer) {
        found = true;
        continue;
      }
      kept.push(line);
    }
    body = kept.join("\n").replace(/\n{3,}/g, "\n\n").replace(/\s+$/g, "");
    return { body, maintainer: found || ticket?.maintainer ? maintainer : "" };
  };

  const encodeEscPos = async (text, qr = null, styleOverride = null, ticket = null) => {
    const style = getReceiptPrintStyle(styleOverride);
    // Staff copies print smaller than the other copies: ESC/POS Font B glyph
    // (ignored by printers that don't support it) and single-size text.
    const staffCopy =
      String(ticket?.copy_role || "").toLowerCase() === "staff";
    const chunks = [];
    chunks.push(new Uint8Array([0x1b, 0x40])); // init
    // Character size from receipt font setting (staff stays single-size).
    const baseMag = staffCopy ? 0x00 : style.escPosMagnification;
    chunks.push(new Uint8Array([0x1d, 0x21, baseMag]));
    chunks.push(new Uint8Array([0x1b, 0x4d, staffCopy ? 0x01 : 0x00])); // Font A/B
    // Always bold + double-strike on hardware so thermal ink stays readable.
    chunks.push(new Uint8Array([0x1b, 0x45, 0x01]));
    chunks.push(new Uint8Array([0x1b, 0x47, 0x01]));
    chunks.push(new Uint8Array([0x1b, 0x61, 0x00])); // left
    const { body, maintainer } = splitMaintainerFromText(text, ticket);
    // Step Total/Units up one size from the configured font so it reads at a glance.
    const grandMag = staffCopy
      ? baseMag
      : baseMag === 0x00
        ? 0x01
        : 0x11;
    const bodyLines = String(body || "").split("\n");
    for (const line of bodyLines) {
      const isGrand = /^\s*(TOTAL|UNITS)\b/i.test(line);
      if (isGrand && grandMag !== baseMag) {
        chunks.push(new Uint8Array([0x1d, 0x21, grandMag]));
        chunks.push(textEncoder.encode(`${line}\n`));
        chunks.push(new Uint8Array([0x1d, 0x21, baseMag]));
      } else {
        chunks.push(textEncoder.encode(`${line}\n`));
      }
    }
    // Reset size/font/bold before QR
    chunks.push(new Uint8Array([0x1d, 0x21, 0x00]));
    chunks.push(new Uint8Array([0x1b, 0x4d, 0x00]));
    chunks.push(new Uint8Array([0x1b, 0x45, 0x00]));
    chunks.push(new Uint8Array([0x1b, 0x47, 0x00]));
    const payload = qr?.payload || qr?.url || "";
    const imageUrl = qr?.image_data_url || "";
    if (payload || imageUrl) {
      chunks.push(new Uint8Array([0x1b, 0x61, 0x01])); // center
      const raster = await encodeEscPosRasterQr(imageUrl, style.paperMm);
      if (raster.length) {
        chunks.push(...raster);
      } else if (payload) {
        chunks.push(...encodeEscPosQr(payload));
      }
      if (qr?.label) {
        chunks.push(textEncoder.encode(`\n${String(qr.label)}\n`));
      }
      chunks.push(new Uint8Array([0x1b, 0x61, 0x00]));
    } else if (qr?.label) {
      chunks.push(textEncoder.encode(`\n${String(qr.label)}\n`));
    }
    // Maintainer is the last printed detail, after the QR.
    if (maintainer) {
      chunks.push(new Uint8Array([0x1b, 0x61, 0x01])); // center
      chunks.push(new Uint8Array([0x1b, 0x45, 0x01]));
      chunks.push(textEncoder.encode(`\n${maintainer}\n`));
      chunks.push(new Uint8Array([0x1b, 0x45, 0x00]));
      chunks.push(new Uint8Array([0x1b, 0x61, 0x00]));
    }
    chunks.push(new Uint8Array([0x0a, 0x0a, 0x0a, 0x0a]));
    // Partial cut — full cut can hang some cheap USB bridges waiting for status.
    chunks.push(new Uint8Array([0x1d, 0x56, 0x01]));
    return concatChunks(chunks);
  };

  const bytesToBase64 = (bytes) => {
    let binary = "";
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
    }
    return btoa(binary);
  };

  const escapeHtml = (value) =>
    String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const ticketCss = (style) => `
  @page { size: ${style.paperWidth} auto; margin: 2mm; }
  html, body {
    width: ${style.paperWidth};
    margin: 0;
    padding: 0;
    background: #fff !important;
    color: #000 !important;
  }
  * {
    box-sizing: border-box;
    color: #000 !important;
    -webkit-print-color-adjust: exact !important;
    print-color-adjust: exact !important;
  }
  body {
    font-family: "Manrope", system-ui, sans-serif;
    font-size: ${style.fontSize};
    font-weight: 800 !important;
    line-height: 1.35;
    padding: ${style.paperMm === "58" ? "2.5mm 2mm 3mm" : "3.5mm 3mm 4mm"};
    -webkit-font-smoothing: none;
    -moz-osx-font-smoothing: unset;
    text-rendering: geometricPrecision;
    text-shadow: 0.3px 0 0 #000, -0.3px 0 0 #000;
  }
  .receipt-ticket-inner { width: 100%; font-weight: 800 !important; }
  .receipt-ticket-brand { text-align: center; }
  .receipt-ticket-logo {
    display: block;
    width: auto;
    max-width: ${style.paperMm === "58" ? "36%" : "42%"};
    max-height: ${style.paperMm === "58" ? "10mm" : "14mm"};
    margin: 0 auto 0.35em;
    object-fit: contain;
  }
  .receipt-ticket-mark {
    margin: 0 0 0.25em;
    font-size: 0.72em;
    font-weight: 800 !important;
    letter-spacing: 0.12em;
    text-transform: uppercase;
  }
  .receipt-ticket-brand h4 {
    margin: 0;
    font-size: ${style.paperMm === "58" ? "1.05em" : "1.15em"};
    font-weight: 900 !important;
    letter-spacing: 0.02em;
  }
  .receipt-ticket-brand p {
    margin: 0.1em 0 0;
    font-size: ${style.paperMm === "58" ? "0.84em" : "0.92em"};
    font-weight: 700 !important;
  }
  .receipt-ticket-branch {
    font-size: 0.88em;
    font-weight: 800 !important;
  }
  .receipt-title-compact,
  .receipt-label-compact { display: none; }
  .receipt-ticket-unit { display: none !important; }
  .receipt-ticket-doc-title {
    margin: ${style.paperMm === "58" ? "0.35em 0 0.2em" : "0.55em 0 0.35em"};
    padding: ${style.paperMm === "58" ? "0.18em 0" : "0.28em 0"};
    text-align: center;
    font-size: ${style.paperMm === "58" ? "0.84em" : "0.92em"};
    font-weight: 900 !important;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    border-top: 1.5px solid #000;
    border-bottom: 1.5px solid #000;
  }
  .receipt-ticket-copy-banner {
    margin: ${style.paperMm === "58" ? "0.05em 0 0.2em" : "0.1em 0 0.35em"};
    padding: ${style.paperMm === "58" ? "0.16em 0.2em" : "0.28em 0.35em"};
    border: 1.5px solid #000;
    text-align: center;
    font-size: ${style.paperMm === "58" ? "0.8em" : "0.9em"};
    font-weight: 900 !important;
    letter-spacing: 0.08em;
    text-transform: uppercase;
  }
  .receipt-ticket-doc-meta {
    display: grid;
    gap: 0.22em;
    margin-top: 0.35em;
  }
  .receipt-ticket-doc-meta > div,
  .receipt-ticket-refs > div {
    display: grid;
    grid-template-columns: ${style.paperMm === "58" ? "3.4em" : "5em"} 1fr;
    gap: 0.3em;
    align-items: baseline;
  }
  ${
    style.paperMm === "58"
      ? `
  .receipt-title-full,
  .receipt-label-full { display: none !important; }
  .receipt-title-compact,
  .receipt-label-compact { display: inline !important; }
  .receipt-ticket-refs-label,
  .receipt-ticket-ref--type,
  .receipt-ticket-auth,
  .receipt-ticket-width-tag { display: none !important; }
  .receipt-ticket-rule { margin: 0.32em 0; }
  .receipt-ticket-parties { gap: 0.35em; }
  .receipt-ticket-lines { gap: 0.28em; }
  `
      : ""
  }
  .receipt-ticket-doc-meta span,
  .receipt-ticket-refs span,
  .receipt-ticket-party-label {
    font-size: 0.82em;
    font-weight: 700 !important;
    text-transform: uppercase;
    letter-spacing: 0.03em;
  }
  .receipt-ticket-doc-meta strong,
  .receipt-ticket-refs strong,
  .receipt-ticket-party strong {
    font-weight: 900 !important;
    word-break: break-word;
  }
  .receipt-ticket-parties {
    display: grid;
    gap: 0.55em;
  }
  .receipt-ticket-party {
    display: grid;
    gap: 0.12em;
  }
  .receipt-ticket-party em {
    font-style: normal;
    font-size: 0.9em;
    font-weight: 700 !important;
  }
  .receipt-ticket-refs { display: grid; gap: 0.18em; }
  .receipt-ticket-rule {
    height: 0;
    margin: 0.55em 0;
    border: 0;
    border-top: 1.5px solid #000 !important;
  }
  .receipt-ticket-lines { display: grid; gap: 0.4em; }
  .receipt-ticket-line {
    display: grid;
    grid-template-columns: ${
      style.paperMm === "58"
        ? "minmax(0, 1fr) 2em 3.2em"
        : "minmax(0, 1fr) 2.2em 3.6em"
    };
    gap: 0.25em;
    align-items: baseline;
    font-weight: 800 !important;
  }
  .receipt-ticket-line--qty {
    grid-template-columns: minmax(0, 1fr) ${
      style.paperMm === "58" ? "2.2em" : "2.6em"
    };
  }
  .receipt-ticket-line > span:nth-child(2),
  .receipt-ticket-line > span:nth-child(3) {
    text-align: right;
    font-variant-numeric: tabular-nums;
    font-weight: 800 !important;
  }
  .receipt-ticket-qty { white-space: nowrap; }
  .receipt-ticket-line--head {
    font-size: 0.78em;
    font-weight: 900 !important;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    border-bottom: 1px solid #000;
    padding-bottom: 0.15em;
    margin-bottom: 0.08em;
  }
  .receipt-ticket-item { min-width: 0; overflow: hidden; }
  .receipt-ticket-item strong {
    display: block;
    font-weight: 900 !important;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .receipt-ticket-detail,
  .receipt-ticket-serial {
    display: block;
    margin-top: 0.06em;
    font-style: normal;
    font-size: 0.82em;
    font-weight: 700 !important;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .receipt-ticket-cancelled {
    margin: 0.3em 0;
    text-align: center;
    font-weight: 900 !important;
    letter-spacing: 0.04em;
  }
  .receipt-ticket-totals {
    display: grid;
    gap: 0.22em;
    font-weight: 800 !important;
  }
  .receipt-ticket-totals > div {
    display: flex;
    justify-content: space-between;
    gap: 0.7em;
    font-weight: 800 !important;
  }
  .receipt-ticket-totals span,
  .receipt-ticket-totals strong {
    font-weight: 800 !important;
  }
  .receipt-ticket-grand {
    margin-top: 0.2em;
    padding: 0.38em 0.15em;
    border-top: 2px solid #000 !important;
    border-bottom: 2px solid #000 !important;
    font-size: ${style.paperMm === "58" ? "1.28em" : "1.38em"};
    line-height: 1.2;
    font-weight: 900 !important;
    letter-spacing: 0.01em;
  }
  .receipt-ticket-grand span { font-weight: 900 !important; }
  .receipt-ticket-grand strong {
    font-size: 1.08em;
    font-weight: 900 !important;
    font-variant-numeric: tabular-nums;
  }
  .receipt-ticket-auth {
    display: flex;
    justify-content: space-between;
    gap: 0.6em;
    margin-top: 0.45em;
    font-size: 0.9em;
    font-weight: 800 !important;
  }
  .receipt-ticket-payment { text-align: center; font-weight: 800 !important; }
  .receipt-ticket-payment-title {
    margin: 0 0 0.25em;
    font-weight: 900 !important;
    font-size: 0.95em;
    letter-spacing: 0.04em;
    text-transform: uppercase;
  }
  .receipt-ticket-payment-lines p {
    margin: 0.08em 0;
    font-weight: 800 !important;
  }
  .receipt-ticket-footer {
    margin: 0;
    text-align: center;
    font-size: 0.9em;
    font-weight: 800 !important;
  }
  .receipt-ticket-return-notice {
    margin-top: 0.35em;
    font-size: 0.82em;
    font-weight: 800 !important;
  }
  .receipt-ticket-maintainer {
    margin-top: 0.35em;
    font-size: 0.82em;
    font-weight: 800 !important;
  }
  .receipt-ticket-qr {
    display: grid;
    justify-items: center;
    gap: 0.25rem;
    margin-top: 0.45rem;
    padding-top: 0.25rem;
  }
  .receipt-ticket-qr img {
    width: ${style.qrSize};
    height: ${style.qrSize};
    image-rendering: pixelated;
    background: #fff;
  }
  .receipt-ticket-qr p {
    margin: 0;
    text-align: center;
    font-size: 0.82em;
    letter-spacing: 0.02em;
    text-transform: uppercase;
    font-weight: 800 !important;
  }
  pre {
    margin: 0;
    font: inherit;
    font-weight: 800 !important;
    white-space: pre-wrap;
    word-break: break-word;
  }
  .qr { margin-top: 8px; text-align: center; white-space: normal; }
  .qr img { width: ${style.qrSize}; height: ${style.qrSize}; image-rendering: pixelated; }
  .qr p {
    margin: 4px 0 0;
    font-size: 0.9em;
    text-transform: uppercase;
    font-weight: 800 !important;
  }
  .qr-text { margin-top: 6px; font-size: 0.95em; font-weight: 800 !important; }
`;

  const maskReceiptForPrint = (text, ticket) => ({
    text: String(text || ""),
    ticket: ticket && typeof ticket === "object" ? ticket : null,
  });

  const compactDocTitle = (ticket) => {
    const type = String(ticket?.doc_type || "").toLowerCase();
    if (type === "credit") return "CREDIT";
    if (type === "quotation") return "QUOTE";
    if (type === "trade_out") return "TRADE OUT";
    if (type === "trade_in") return "TRADE IN";
    return "RECEIPT";
  };

  const copyDocumentTitle = (ticket) => {
    const existing = String(ticket?.document_title || "").trim();
    const role = String(ticket?.copy_role || "").toLowerCase();
    const roleWord =
      role === "customer"
        ? "CUSTOMER"
        : role === "staff"
          ? "STAFF"
          : role === "cashier"
            ? "CASHIER"
            : "";
    if (existing && roleWord && existing.toUpperCase().includes(roleWord)) {
      return existing.toUpperCase();
    }
    const base = compactDocTitle(ticket);
    return roleWord ? `${roleWord} ${base}` : existing.toUpperCase() || base;
  };

  const renderTicketHtml = (ticket, qr = null, paperMm = "80") => {
    const t = ticket && typeof ticket === "object" ? ticket : null;
    if (!t || !t.shop_name) return "";
    const compact = paperMm === "58";
    const includeQr = t.include_qr !== false;

    const metaRow = (label, value, extraClass = "") =>
      value
        ? `<div${extraClass ? ` class="${extraClass}"` : ""}><span>${escapeHtml(
            label
          )}</span><strong>${escapeHtml(value)}</strong></div>`
        : "";

    const qtyOnly = Boolean(t.qty_only);
    const linesHtml = t.cancelled
      ? `<p class="receipt-ticket-cancelled">*** CANCELLED / RETURNED ***</p>`
      : (t.lines || [])
          .map((line) => {
            const detail = String(line.detail || "").trim();
            const detailHtml = detail
              ? `<em class="receipt-ticket-detail">${escapeHtml(detail)}</em>`
              : "";
            const serials = (line.serials || [])
              .map((s) => `<em class="receipt-ticket-serial">SN ${escapeHtml(s)}</em>`)
              .join("");
            const extra = Number(line.serials_extra || 0);
            const extraHtml =
              extra > 0
                ? `<em class="receipt-ticket-serial">+${extra} more serials</em>`
                : "";
            if (qtyOnly) {
              return `<div class="receipt-ticket-line receipt-ticket-line--qty">
  <span class="receipt-ticket-item">
    <strong>${escapeHtml(line.name || "Item")}</strong>
    ${detailHtml}${serials}${extraHtml}
  </span>
  <span class="receipt-ticket-qty">${escapeHtml(line.qty ?? "")}</span>
</div>`;
            }
            return `<div class="receipt-ticket-line">
  <span class="receipt-ticket-item">
    <strong>${escapeHtml(line.name || "Item")}</strong>
    ${detailHtml}${serials}${extraHtml}
  </span>
  <span class="receipt-ticket-qty">${escapeHtml(line.qty ?? "")}</span>
  <span>${escapeHtml(line.total || "0")}</span>
</div>`;
          })
          .join("");

    const paymentDetails = t.payment_details || {};
    const paymentLines = paymentDetails.lines || [];

    const qrReady = Boolean(includeQr && qr?.ready && qr?.image_data_url);
    const qrImageSrc = qrReady
      ? String(qr.image_data_url).replace(/"/g, "&quot;")
      : "";
    const qrBlock = `<div class="receipt-ticket-qr" data-receipt-qr-block${
      qrReady ? "" : " hidden"
    }>
  <img src="${qrImageSrc}" alt="Receipt QR code" data-receipt-qr-image${
      qrReady ? "" : " hidden"
    }>
  <p data-receipt-qr-label>${qrReady ? escapeHtml(qr.label || "Scan QR") : ""}</p>
</div>`;

    const logo = t.logo_url
      ? `<img class="receipt-ticket-logo" src="${escapeHtml(t.logo_url)}" alt="">`
      : "";

    const taxBlock = t.show_tax
      ? `<div><span>Subtotal</span><strong>KSh ${escapeHtml(
          t.subtotal || "0"
        )}</strong></div>
<div><span>Tax (${escapeHtml(t.tax_percent || "0")}%)</span><strong>KSh ${escapeHtml(
          t.tax_amount || "0"
        )}</strong></div>`
      : "";

    const totalsBlock = qtyOnly
      ? `<div class="receipt-ticket-grand">
      <span>Units</span><strong>${escapeHtml(
        t.total_units ??
          (t.lines || []).reduce((sum, line) => sum + Number(line.qty || 0), 0)
      )}</strong>
    </div>`
      : "";

    const linesHead = qtyOnly
      ? `<div class="receipt-ticket-line receipt-ticket-line--head receipt-ticket-line--qty">
      <span>Item</span><span class="receipt-ticket-qty">Qty</span>
    </div>`
      : `<div class="receipt-ticket-line receipt-ticket-line--head">
      <span>Item</span>
      <span class="receipt-ticket-qty">Qty</span>
      <span>Total</span>
    </div>`;

    const mark = (t.mark || "").trim();
    const shopName = t.shop_name || "";
    const markHtml =
      mark && mark.toUpperCase() !== String(shopName).toUpperCase()
        ? `<p class="receipt-ticket-mark">${escapeHtml(mark)}</p>`
        : "";

    const combinedTitle = copyDocumentTitle(t);
    const documentTitle = combinedTitle || t.document_title || "Receipt";
    const compactTitle = combinedTitle || compactDocTitle(t);
    const docNumberLabel = t.doc_number_label || "No.";
    const authorisedLabel = t.authorised_label || "Served by";
    const partyLabel = t.party_label || "Customer";

    const partyPhoneFull = String(t.party_phone_full || t.party_phone || "");
    const partyPhoneDisplay = String(t.party_phone || "");
    const partyPhoneHtml = partyPhoneDisplay
      ? `<em data-receipt-client-phone data-full-phone="${escapeHtml(partyPhoneFull)}">
  <span class="receipt-phone-screen">${escapeHtml(partyPhoneDisplay)}</span>
  <span class="receipt-phone-print">${escapeHtml(partyPhoneDisplay)}</span>
</em>`
      : "";

    const partyBlock =
      t.route_from || t.route_to
        ? `<div class="receipt-ticket-party">
  <span class="receipt-ticket-party-label">Transfer</span>
  ${t.route_from ? `<strong>From: ${escapeHtml(t.route_from)}</strong>` : ""}
  ${t.route_to ? `<strong>To: ${escapeHtml(t.route_to)}</strong>` : ""}
</div>`
        : `<div class="receipt-ticket-party">
  <span class="receipt-ticket-party-label">${escapeHtml(partyLabel)}</span>
  <strong>${escapeHtml(t.client || "—")}</strong>
  ${partyPhoneHtml}
</div>`;

    const deliveryRefs =
      t.has_delivery || t.delivery_location
        ? `${metaRow("Rider", t.delivery_rider)}${metaRow(
            "Delivery",
            t.delivery_location
          )}`
        : "";
    const refsBlock = `<div class="receipt-ticket-refs">
  ${metaRow("Branch", t.receiving_branch)}
  ${metaRow("Category", t.expense_category)}
  ${metaRow("Status", t.status)}
  ${metaRow("Pay by", t.credit_due_date)}
  ${metaRow(authorisedLabel, t.cashier)}
  ${deliveryRefs}
</div>`;

    const docTypeClass = t.doc_type
      ? ` receipt-ticket-inner--${escapeHtml(t.doc_type)}`
      : "";

    const numberMeta = t.receipt_number
      ? `<div><span>${escapeHtml(docNumberLabel)}</span><strong data-receipt-ticket-number>${escapeHtml(
          t.receipt_number
        )}</strong></div>`
      : "";

    const shopPhoneHtml = t.shop_phone
      ? `<p data-receipt-ticket-phone>${escapeHtml(t.shop_phone)}</p>`
      : `<p data-receipt-ticket-phone hidden></p>`;

    const paymentMethodLabel = String(t.payment_method_label || "").trim();
    const paymentSplit = Array.isArray(t.payment_split) ? t.payment_split : [];
    const paymentRef = String(t.payment_reference || "").trim();
    const paidRows =
      `${paymentMethodLabel
        ? `<div><span>Paid via</span><strong>${escapeHtml(paymentMethodLabel)}</strong></div>`
        : ""}${paymentSplit
        .map(
          (part) =>
            `<div><span>${escapeHtml(part?.label || "")}</span><strong>KSh ${escapeHtml(
              part?.amount || "0"
            )}</strong></div>`
        )
        .join("")}${t.show_amount_paid
        ? `<div><span>Paid</span><strong>KSh ${escapeHtml(t.amount_paid || "0")}</strong></div>`
        : ""}${t.balance_due
        ? `<div><span>Balance</span><strong>KSh ${escapeHtml(t.balance_due)}</strong></div>`
        : ""}${paymentRef
        ? `<div><span>M-Pesa ref</span><strong>${escapeHtml(paymentRef)}</strong></div>`
        : ""}`;

    const totalsWithPaid = qtyOnly
      ? totalsBlock
      : `${taxBlock}
    <div class="receipt-ticket-grand">
      <span>Total</span><strong>KSh ${escapeHtml(t.total || "0")}</strong>
    </div>${paidRows}`;

    const paymentDetailsBlock = `<div class="receipt-ticket-payment" data-receipt-payment-block${
      paymentLines.length ? "" : " hidden"
    }>
  <div class="receipt-ticket-rule" aria-hidden="true"></div>
  <p class="receipt-ticket-payment-title" data-receipt-payment-title>${
    paymentLines.length
      ? `M-Pesa ${escapeHtml(paymentDetails.label || "")}`
      : ""
  }</p>
  <div class="receipt-ticket-payment-lines" data-receipt-payment-lines>
    ${paymentLines.map((line) => `<p>${escapeHtml(line)}</p>`).join("")}
  </div>
</div>`;

    return `<div class="receipt-ticket-inner${docTypeClass}">
  <div class="receipt-ticket-brand">
    ${logo}
    ${markHtml}
    <h4>${escapeHtml(shopName)}</h4>
    ${t.shop_location ? `<p>${escapeHtml(t.shop_location)}</p>` : ""}
    ${shopPhoneHtml}
    ${
      t.shop_branch
        ? `<p class="receipt-ticket-branch">${escapeHtml(t.shop_branch)}</p>`
        : ""
    }
  </div>
  <p class="receipt-ticket-doc-title">
    <span class="receipt-title-full">${escapeHtml(documentTitle)}</span>
    <span class="receipt-title-compact">${escapeHtml(compactTitle)}</span>
  </p>
  <div class="receipt-ticket-doc-meta">
    ${numberMeta}
    ${metaRow("Date", t.date)}
  </div>
  <div class="receipt-ticket-rule" aria-hidden="true"></div>
  <div class="receipt-ticket-parties">
    ${partyBlock}
    ${refsBlock}
  </div>
  <div class="receipt-ticket-rule" aria-hidden="true"></div>
  <div class="receipt-ticket-lines">
    ${linesHead}
    ${linesHtml}
  </div>
  <div class="receipt-ticket-rule" aria-hidden="true"></div>
  <div class="receipt-ticket-totals">
    ${totalsWithPaid}
  </div>
  ${paymentDetailsBlock}
  <div class="receipt-ticket-rule" aria-hidden="true"></div>
  <p class="receipt-ticket-footer">${escapeHtml(
    t.footer || "Thank you for shopping with us"
  )}</p>
  <p class="receipt-ticket-footer receipt-ticket-return-notice" data-receipt-return-notice${
    t.return_notice ? "" : " hidden"
  }>${escapeHtml(t.return_notice || "Goods once bought cannot be returned")}</p>
  ${qrBlock}
  <p class="receipt-ticket-footer receipt-ticket-maintainer" data-receipt-maintainer${
    t.maintainer ? "" : " hidden"
  }>${escapeHtml(t.maintainer || "")}</p>
</div>`;
  };

  const buildReceiptBodyHtml = (text, qr, ticket, style) => {
    const prepared = maskReceiptForPrint(text, ticket);
    const ticketHtml = renderTicketHtml(prepared.ticket, qr, style.paperMm);
    if (ticketHtml) return ticketHtml;
    const { body, maintainer } = splitMaintainerFromText(
      prepared.text,
      prepared.ticket
    );
    const qrReady = Boolean(qr?.ready && qr?.image_data_url);
    const qrHtml = qrReady
      ? `<div class="qr"><img src="${String(qr.image_data_url).replace(
          /"/g,
          "&quot;"
        )}" alt="QR"><p>${escapeHtml(qr.label || "Scan QR")}</p></div>`
      : qr?.payload
        ? `<p class="qr-text">QR: ${escapeHtml(qr.payload)}</p>`
        : "";
    const maintainerHtml = maintainer
      ? `<p class="receipt-ticket-footer receipt-ticket-maintainer">${escapeHtml(
          maintainer
        )}</p>`
      : "";
    return `<pre>${escapeHtml(body || "")}</pre>${qrHtml}${maintainerHtml}`;
  };

  const printHtmlDocument = (bodyHtml, label, style) =>
    new Promise((resolve, reject) => {
      try {
        const frame = document.createElement("iframe");
        frame.setAttribute("aria-hidden", "true");
        frame.title = `${label} print`;
        frame.style.cssText =
          "position:fixed;right:0;bottom:0;width:0;height:0;border:0;opacity:0;pointer-events:none;";
        let settled = false;
        const settle = (fn, arg) => {
          if (settled) return;
          settled = true;
          fn(arg);
        };
        const cleanup = () => {
          window.setTimeout(() => frame.remove(), 1500);
        };
        // Resolve on iframe "load", but never wait longer than ~900ms: the
        // receipt layout is the inline <style> — fonts.css only adds the
        // Manrope face and may not be cached. Some callers race this print
        // against a page refresh, so the dialog must open promptly.
        const loaded = new Promise((done) => {
          const timer = window.setTimeout(done, 900);
          frame.addEventListener(
            "load",
            () => {
              window.clearTimeout(timer);
              done();
            },
            { once: true }
          );
        });
        document.body.appendChild(frame);
        // srcdoc keeps the document same-origin (X-Frame-Options: DENY safe)
        // and gives a reliable iframe "load" event — unlike doc.write(), where
        // contentWindow.onload can race the initial about:blank load and never
        // fire, silently suppressing the Windows print dialog.
        frame.srcdoc = `<!doctype html><html><head><meta charset="utf-8"><title>Receipt · ${escapeHtml(label)}</title>
<link rel="stylesheet" href="/static/css/fonts.css?v=20261019-assets">
<style>${ticketCss(style)}
.receipt-copy + .receipt-copy { break-before: page; page-break-before: always; }</style></head><body>
${bodyHtml}
</body></html>`;
        loaded
          .then(() => new Promise((done) => window.setTimeout(done, 60)))
          .then(() => {
            const win = frame.contentWindow;
            if (!win) throw new Error("Could not open the Windows print dialog.");
            win.focus();
            win.print();
            cleanup();
            settle(resolve, true);
          })
          .catch((err) => {
            cleanup();
            settle(
              reject,
              err instanceof Error
                ? err
                : new Error("Could not open the Windows print dialog.")
            );
          });
      } catch (err) {
        reject(err);
      }
    });

  /**
   * Print several receipt copies (customer / staff / cashier) as ONE document
   * — a single Windows print dialog; each copy starts a new page so the
   * printer driver cuts between them.
   */
  const copyFontScale = (copy) => {
    const scale = Number(copy?.ticket?.font_scale);
    return Number.isFinite(scale) && scale > 0 && scale < 1 ? scale : 1;
  };

  const browserPrintCopies = (copies, label = "Receipt", styleOverride = null) => {
    const style = getReceiptPrintStyle(styleOverride);
    const bodies = (Array.isArray(copies) ? copies : [])
      .map((copy) => {
        const html = buildReceiptBodyHtml(
          copy?.text || "",
          copy?.qr || null,
          copy?.ticket || null,
          style
        );
        if (!html) return "";
        const scale = copyFontScale(copy);
        const scaleAttr =
          scale < 1
            ? ` style="font-size: calc(${style.fontSize} * ${scale})"`
            : "";
        return `<div class="receipt-copy"${scaleAttr}>${html}</div>`;
      })
      .filter(Boolean);
    if (!bodies.length) return Promise.resolve(false);
    return printHtmlDocument(bodies.join(""), label, style);
  };

  const browserPrint = (
    text,
    qr = null,
    label = "USB",
    styleOverride = null,
    ticket = null
  ) => browserPrintCopies([{ text, qr, ticket }], label, styleOverride);

  const getCsrfToken = () =>
    document.querySelector("[name=csrfmiddlewaretoken]")?.value ||
    document.cookie
      .split("; ")
      .find((row) => row.startsWith("csrftoken="))
      ?.split("=")[1] ||
    "";

  const Session = () => window.RichcomPrinterSession || null;

  const loadStore = () => {
    try {
      const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}") || {};
      return Session()?.normalizeStore?.(raw) || raw;
    } catch (_) {
      return {};
    }
  };

  const saveStore = (store) => {
    try {
      const normalized = Session()?.normalizeStore?.(store) || store;
      localStorage.setItem(STORAGE_KEY, JSON.stringify(normalized));
    } catch (_) {
      /* ignore */
    }
  };

  // persisted=false → real unload; persisted=true → Chrome stashed us in the
  // back/forward cache (timers freeze, resume on restore — keep printing live).
  let pageUnloading = false;
  window.addEventListener("pagehide", (event) => {
    pageUnloading = !event.persisted;
  });
  window.addEventListener("pageshow", () => {
    pageUnloading = false;
  });

  const createBluetoothDriver = () => {
    let device = null;
    let server = null;
    let characteristic = null;
    let scanned = null;
    let explicitDisconnect = false;
    let reconnectTimer = null;

    const findWritableCharacteristic = async (gattServer) => {
      for (const serviceUuid of BT_SERVICES) {
        try {
          const service = await gattServer.getPrimaryService(serviceUuid);
          const chars = await service.getCharacteristics();
          for (const ch of chars) {
            if (ch.properties.write || ch.properties.writeWithoutResponse) {
              return ch;
            }
          }
        } catch (_) {
          /* try next service */
        }
      }
      const services = await gattServer.getPrimaryServices();
      for (const service of services) {
        const chars = await service.getCharacteristics();
        for (const ch of chars) {
          if (ch.properties.write || ch.properties.writeWithoutResponse) {
            return ch;
          }
        }
      }
      return null;
    };

    return {
      channel: "bluetooth",
      async isSupported() {
        return Boolean(navigator.bluetooth?.requestDevice);
      },
      async scan() {
        if (!(await this.isSupported())) {
          throw new Error("Web Bluetooth is not supported in this browser.");
        }
        scanned = await navigator.bluetooth.requestDevice({
          acceptAllDevices: true,
          optionalServices: BT_SERVICES,
        });
        return [
          {
            id: scanned.id,
            name: scanned.name || "Bluetooth printer",
            device: scanned,
          },
        ];
      },
      async connect(selected) {
        let target = selected?.device || scanned;
        // Pair + connect in one gesture when Connect is pressed without a prior Scan.
        if (!target) {
          const found = await this.scan();
          target = found[0]?.device || scanned;
        }
        if (!target) {
          throw new Error("No Bluetooth printer selected.");
        }
        if (!target.gatt) {
          throw new Error("Selected device does not support GATT.");
        }
        explicitDisconnect = false;
        if (reconnectTimer) {
          window.clearTimeout(reconnectTimer);
          reconnectTimer = null;
        }
        const onGone = () => {
          if (explicitDisconnect || pageUnloading) return;
          device = null;
          server = null;
          characteristic = null;
          window.RichcomPrinter?.notifyTransportLost?.("bluetooth");
        };
        target.removeEventListener("gattserverdisconnected", onGone);
        target.addEventListener("gattserverdisconnected", onGone);
        server = await withTimeout(
          target.gatt.connect(),
          15000,
          "Bluetooth connect timed out. Keep the printer on and in range, then try again."
        );
        characteristic = await findWritableCharacteristic(server);
        if (!characteristic) {
          try {
            target.gatt.disconnect();
          } catch (_) {
            /* ignore */
          }
          throw new Error("Connected, but no writable printer characteristic was found.");
        }
        device = target;
        scanned = target;
        const store = loadStore();
        const next = Session()?.markConnected
          ? Session().markConnected(store, "bluetooth", target.name || "Bluetooth printer", {
              bluetooth: { deviceId: target.id, name: target.name || "Bluetooth printer" },
            })
          : {
              ...store,
              activeChannel: "bluetooth",
              wantConnected: true,
              bluetooth: { deviceId: target.id, name: target.name || "Bluetooth printer" },
            };
        saveStore(next);
        return { name: target.name || "Bluetooth printer", id: target.id };
      },
      async disconnect({ explicit = true } = {}) {
        explicitDisconnect = Boolean(explicit);
        if (reconnectTimer) {
          window.clearTimeout(reconnectTimer);
          reconnectTimer = null;
        }
        try {
          if (device?.gatt?.connected) device.gatt.disconnect();
        } catch (_) {
          /* ignore */
        }
        device = null;
        server = null;
        characteristic = null;
      },
      async restore(saved) {
        const deviceId = saved?.deviceId || loadStore().bluetooth?.deviceId;
        const savedName = saved?.name || loadStore().bluetooth?.name || "Bluetooth printer";
        if (!deviceId) {
          return { ok: false, deferred: true, reason: "missing_device", name: savedName };
        }
        if (!navigator.bluetooth?.getDevices) {
          return { ok: false, deferred: true, reason: "unsupported", name: savedName };
        }
        let devices = [];
        try {
          devices = await navigator.bluetooth.getDevices();
        } catch (_) {
          return { ok: false, deferred: true, reason: "get_devices_failed", name: savedName };
        }
        const target = devices.find((row) => row.id === deviceId) || null;
        if (!target) {
          return { ok: false, deferred: true, reason: "not_permitted", name: savedName };
        }
        try {
          const info = await this.connect({ device: target, id: target.id, name: target.name });
          return { ok: true, info };
        } catch (err) {
          return {
            ok: false,
            deferred: true,
            reason: "connect_failed",
            name: savedName,
            error: err?.message || String(err),
          };
        }
      },
      isConnected() {
        return Boolean(device?.gatt?.connected && characteristic);
      },
      getName() {
        return device?.name || loadStore().bluetooth?.name || "";
      },
      async print(bytes) {
        if (!this.isConnected()) {
          throw new Error("Bluetooth printer is not connected.");
        }
        const chunkSize = 100;
        for (let i = 0; i < bytes.length; i += chunkSize) {
          const slice = bytes.slice(i, i + chunkSize);
          const writePromise = characteristic.properties.writeWithoutResponse
            ? characteristic.writeValueWithoutResponse(slice)
            : characteristic.writeValue(slice);
          await withTimeout(
            writePromise,
            5000,
            "Bluetooth write timed out. Disconnect and reconnect the printer."
          );
        }
      },
    };
  };

  const createUsbDriver = () => {
    let port = null;
    let usbDevice = null;
    let endpointOut = null;
    let mode = ""; // "system" | "serial" | "usb"
    let printMode = "system"; // "system" | "raw"
    let scannedPort = null;
    let scannedUsb = null;
    let label = "";
    let baudRate = 9600;
    let windowsPrinterName = "";

    const serialOpenOptions = (rate) => ({
      baudRate: rate,
      dataBits: 8,
      stopBits: 1,
      parity: "none",
      bufferSize: 8192,
      flowControl: "none",
    });

    const readCardOptions = (card) => {
      const modeValue =
        card?.querySelector("[data-printer-usb-mode]")?.value || "system";
      const baudValue = Number(
        card?.querySelector("[data-printer-usb-baud]")?.value || 9600
      );
      printMode = modeValue === "raw" ? "raw" : "system";
      baudRate =
        Number.isFinite(baudValue) && baudValue > 0 ? baudValue : 9600;
      return { printMode, baudRate };
    };

    const forceClosePort = async (target) => {
      if (!target) return;
      try {
        if (target.readable) {
          const reader = target.readable.getReader();
          try {
            await reader.cancel();
          } catch (_) {
            /* ignore */
          } finally {
            try {
              reader.releaseLock();
            } catch (_) {
              /* ignore */
            }
          }
        }
      } catch (_) {
        /* ignore */
      }
      try {
        if (target.writable) {
          const writer = target.writable.getWriter();
          try {
            await writer.close();
          } catch (_) {
            try {
              writer.releaseLock();
            } catch (_) {
              /* ignore */
            }
          }
        }
      } catch (_) {
        /* ignore */
      }
      try {
        await target.close();
      } catch (_) {
        /* ignore */
      }
    };

    const serialOpenErrorMessage = (err) => {
      const raw = String(err?.message || err || "");
      if (/Failed to open serial port|NetworkError|InvalidStateError|open/i.test(raw)) {
        return (
          "Could not open the COM port — Windows (or another app) likely has it locked. " +
          'Switch USB mode to "Windows printer (shows in Print Queue)", click Connect, then Test print. ' +
          "Raw COM only works if no Windows driver is using that port."
        );
      }
      return raw || "Could not open the USB serial port.";
    };

    const releaseSerial = async () => {
      await forceClosePort(port);
      port = null;
    };

    const releaseUsb = async () => {
      try {
        if (usbDevice?.opened) await usbDevice.close();
      } catch (_) {
        /* ignore */
      }
      usbDevice = null;
      endpointOut = null;
    };

    const writeSerial = async (bytes) => {
      if (!port?.writable) {
        throw new Error("USB serial port is not writable.");
      }
      const writer = port.writable.getWriter();
      try {
        const chunkSize = 512;
        for (let i = 0; i < bytes.length; i += chunkSize) {
          const slice = bytes.slice(i, i + chunkSize);
          await withTimeout(
            writer.write(slice),
            6000,
            "USB write timed out. Check the cable/baud rate, then reconnect."
          );
        }
        await withTimeout(
          writer.ready,
          4000,
          "USB printer buffer did not drain. Try Disconnect, then Connect again."
        );
      } finally {
        try {
          writer.releaseLock();
        } catch (_) {
          /* ignore */
        }
      }
    };

    const openSerialPort = async (target, rates) => {
      await forceClosePort(target);
      // Brief pause so Windows releases the handle after close.
      await new Promise((r) => window.setTimeout(r, 200));
      let lastError = null;
      for (const rate of rates) {
        try {
          await forceClosePort(target);
          await target.open(serialOpenOptions(rate));
          return rate;
        } catch (err) {
          lastError = err;
          await forceClosePort(target);
          await new Promise((r) => window.setTimeout(r, 150));
        }
      }
      throw new Error(serialOpenErrorMessage(lastError));
    };

    return {
      channel: "usb",
      usesBrowserPrint() {
        return mode === "system";
      },
      async isSupported() {
        return true;
      },
      async scan(card) {
        readCardOptions(card);
        if (printMode === "system") {
          return [
            {
              id: "usb-windows",
              name: "Windows USB printer",
              kind: "system",
            },
          ];
        }
        if (!navigator.serial?.requestPort) {
          if (navigator.usb?.requestDevice) {
            scannedUsb = await navigator.usb.requestDevice({
              filters: [{ classCode: 7 }, {}],
            });
            return [
              {
                id: `usb-${scannedUsb.vendorId}-${scannedUsb.productId}`,
                name: scannedUsb.productName || "USB printer",
                kind: "usb",
                device: scannedUsb,
              },
            ];
          }
          throw new Error(
            "Raw COM needs Chrome/Edge Web Serial. Prefer Windows printer mode for driver-installed USB printers."
          );
        }
        try {
          scannedPort = await navigator.serial.requestPort();
        } catch (err) {
          if (err?.name === "NotFoundError") {
            throw new Error("No serial port selected.");
          }
          throw new Error(serialOpenErrorMessage(err));
        }
        const info = scannedPort.getInfo?.() || {};
        return [
          {
            id: `serial-${info.usbVendorId || "port"}-${info.usbProductId || "0"}`,
            name: "USB serial printer",
            kind: "serial",
            port: scannedPort,
          },
        ];
      },
      async connect(selected, card) {
        readCardOptions(card);
        await this.disconnect({ explicit: false });

        if (printMode === "system" || selected?.kind === "system" || selected?.kind === "usb_windows") {
          mode = "system";
          windowsPrinterName = String(
            selected?.windowsName || selected?.name || "Windows USB printer"
          ).replace(/^USB\s*·\s*/i, "");
          label = windowsPrinterName || "Windows USB printer";
          const store = loadStore();
          const next = Session()?.markConnected
            ? Session().markConnected(store, "usb", label, {
                usb: { printMode: "system", windowsPrinterName: label },
              })
            : { ...store, usb: { printMode: "system", windowsPrinterName: label } };
          saveStore(next);
          return { name: label, id: selected?.id || "usb-windows" };
        }

        let kind = selected?.kind || "";
        let target = selected?.port || scannedPort || null;

        if (!kind && !target && navigator.serial?.requestPort) {
          // Connect without Scan: prompt for a port now.
          try {
            target = await navigator.serial.requestPort();
            scannedPort = target;
            kind = "serial";
          } catch (err) {
            if (err?.name === "NotFoundError") {
              throw new Error("No serial port selected.");
            }
            throw new Error(serialOpenErrorMessage(err));
          }
        }

        if (!kind) {
          kind = target ? "serial" : scannedUsb || selected?.device ? "usb" : "";
        }

        if (kind === "serial" || target) {
          target = target || selected?.port || scannedPort;
          if (!target) {
            throw new Error("Scan for a USB COM port first, or use Windows printer mode.");
          }
          const preferred = [baudRate, 9600, 115200, 57600, 38400].filter(
            (v, i, arr) => arr.indexOf(v) === i
          );
          try {
            baudRate = await openSerialPort(target, preferred);
          } catch (err) {
            // Most USB receipt printers with Windows drivers cannot be opened via Web Serial.
            throw new Error(serialOpenErrorMessage(err));
          }
          port = target;
          scannedPort = target;
          mode = "serial";
          label = `USB serial printer (${baudRate})`;
          const info = target.getInfo?.() || {};
          const store = loadStore();
          const usbMeta = {
            printMode: "raw",
            baudRate,
            vendorId: info.usbVendorId,
            productId: info.usbProductId,
          };
          const next = Session()?.markConnected
            ? Session().markConnected(store, "usb", label, { usb: usbMeta })
            : { ...store, usb: usbMeta };
          saveStore(next);
          return { name: label, id: selected?.id || "serial" };
        }

        const usbTarget = selected?.device || scannedUsb;
        if (!usbTarget) {
          throw new Error(
            "No USB device selected. Use Windows printer mode, or Scan a raw COM port first."
          );
        }
        try {
          await usbTarget.open();
        } catch (err) {
          throw new Error(
            "Could not open the USB device. Switch to Windows printer mode if this printer has a Windows driver."
          );
        }
        if (!usbTarget.configuration) {
          await usbTarget.selectConfiguration(1);
        }
        const iface = [...(usbTarget.configuration?.interfaces || [])].find((item) =>
          item.alternates.some((alt) =>
            alt.endpoints.some((ep) => ep.direction === "out")
          )
        );
        if (!iface) {
          await usbTarget.close();
          throw new Error("No USB OUT endpoint found on this device.");
        }
        const alt =
          iface.alternates.find((a) =>
            a.endpoints.some((ep) => ep.direction === "out")
          ) || iface.alternates[0];
        await usbTarget.claimInterface(iface.interfaceNumber);
        if (alt.alternateSetting != null) {
          try {
            await usbTarget.selectAlternateInterface(
              iface.interfaceNumber,
              alt.alternateSetting
            );
          } catch (_) {
            /* ignore */
          }
        }
        endpointOut = alt.endpoints.find((ep) => ep.direction === "out");
        if (!endpointOut) {
          await usbTarget.close();
          throw new Error("No USB OUT endpoint found on this device.");
        }
        usbDevice = usbTarget;
        mode = "usb";
        label = usbTarget.productName || selected?.name || "USB printer";
        const store = loadStore();
        const usbMeta = {
          printMode: "raw",
          baudRate,
          vendorId: usbTarget.vendorId,
          productId: usbTarget.productId,
        };
        const next = Session()?.markConnected
          ? Session().markConnected(store, "usb", label, { usb: usbMeta })
          : { ...store, usb: usbMeta };
        saveStore(next);
        return { name: label, id: selected?.id || `usb-${usbTarget.vendorId}` };
      },
      async disconnect({ explicit = true } = {}) {
        await releaseSerial();
        await releaseUsb();
        if (explicit && scannedPort) {
          await forceClosePort(scannedPort);
        }
        mode = "";
        label = "";
        windowsPrinterName = "";
      },
      async restore(saved) {
        const usb = saved || loadStore().usb || {};
        // restorePlan passes {kind:"serial"|"usb"} for raw sessions without a
        // printMode field — treat those kinds as raw so a raw session never
        // restores as "Windows printer" mode (which would route raw ESC/POS
        // jobs through the Windows print dialog).
        const printMode =
          usb.printMode === "raw" ||
          usb.kind === "serial" ||
          usb.kind === "usb"
            ? "raw"
            : "system";
        if (printMode === "system") {
          mode = "system";
          windowsPrinterName = String(
            usb.windowsPrinterName || loadStore().name || "Windows USB printer"
          );
          label = windowsPrinterName;
          return { ok: true, info: { name: label, id: "usb-windows" } };
        }
        baudRate = Number(usb.baudRate || 9600) || 9600;
        if (navigator.serial?.getPorts) {
          try {
            const ports = await navigator.serial.getPorts();
            let target = null;
            if (usb.vendorId != null) {
              target =
                ports.find((p) => {
                  const info = p.getInfo?.() || {};
                  return (
                    Number(info.usbVendorId) === Number(usb.vendorId) &&
                    (usb.productId == null ||
                      Number(info.usbProductId) === Number(usb.productId))
                  );
                }) || null;
            }
            if (!target && ports.length === 1) target = ports[0];
            if (!target && ports.length > 1) target = ports[0];
            if (target) {
              const preferred = [baudRate, 9600, 115200, 57600, 38400].filter(
                (v, i, arr) => arr.indexOf(v) === i
              );
              baudRate = await openSerialPort(target, preferred);
              port = target;
              scannedPort = target;
              mode = "serial";
              label = `USB serial printer (${baudRate})`;
              return { ok: true, info: { name: label, id: "serial" } };
            }
          } catch (err) {
            return {
              ok: false,
              deferred: true,
              reason: "serial_restore_failed",
              name: loadStore().name || "USB serial printer",
              error: err?.message || String(err),
            };
          }
        }
        return {
          ok: false,
          deferred: true,
          reason: "needs_user_gesture",
          name: loadStore().name || "USB serial printer",
        };
      },
      isConnected() {
        if (mode === "system") return true;
        if (mode === "serial") return Boolean(port);
        return Boolean(usbDevice && endpointOut);
      },
      getName() {
        return label || loadStore().usb?.windowsPrinterName || "";
      },
      async print(bytes) {
        if (!this.isConnected()) {
          throw new Error("USB printer is not connected.");
        }
        if (mode === "system") {
          throw new Error("SYSTEM_PRINT");
        }
        if (mode === "serial") {
          await writeSerial(bytes);
          return;
        }
        const chunkSize = endpointOut.packetSize || 64;
        for (let i = 0; i < bytes.length; i += chunkSize) {
          const slice = bytes.slice(i, i + chunkSize);
          await withTimeout(
            usbDevice.transferOut(endpointOut.endpointNumber, slice),
            6000,
            "USB transfer timed out."
          );
        }
      },
    };
  };

  const createWifiDriver = () => {
    let host = "";
    let port = 9100;
    let connected = false;
    let relayUrl = "";
    let scanUrl = "";
    let configUrl = "";
    let defaults = { host: "", port: 9100 };
    let localNet = {
      ips: [],
      networks: [],
      hosted: false,
      agent: false,
      agentAlive: false,
      fromAgent: false,
    };
    // True when the hosted server queued the job for the shop's local agent.
    let viaAgent = false;
    const displayName = () =>
      `Wi‑Fi printer ${host}:${port}${viaAgent ? " · via agent" : ""}`;

    return {
      channel: "wifi",
      setRelayUrl(url) {
        relayUrl = url || "";
      },
      setScanUrl(url) {
        scanUrl = url || "";
      },
      setConfigUrl(url) {
        configUrl = url || "";
      },
      setDefaults(next) {
        const nextHost = String(next?.host || "").trim();
        const nextPort = Number(next?.port || 9100);
        defaults = {
          host: nextHost,
          port:
            Number.isFinite(nextPort) && nextPort > 0 && nextPort <= 65535
              ? nextPort
              : 9100,
        };
      },
      getDefaults() {
        return { ...defaults };
      },
      getLocalNet() {
        return {
          ips: [...localNet.ips],
          networks: [...localNet.networks],
          hosted: localNet.hosted,
          agent: localNet.agent,
          agentAlive: localNet.agentAlive,
          fromAgent: localNet.fromAgent,
        };
      },
      async fetchConfig() {
        if (!configUrl) return null;
        try {
          const response = await fetch(configUrl, {
            method: "GET",
            headers: { Accept: "application/json" },
            credentials: "same-origin",
          });
          const data = await response.json().catch(() => ({}));
          if (!response.ok || !data.ok) return null;
          this.setDefaults({ host: data.host, port: data.port });
          localNet = {
            ips: Array.isArray(data.local_ips) ? data.local_ips : [],
            networks: Array.isArray(data.networks) ? data.networks : [],
            hosted: Boolean(data.hosted),
            agent: Boolean(data.agent),
            agentAlive: Boolean(data.agent_alive),
            fromAgent: Boolean(data.from_agent),
          };
          return data;
        } catch (_) {
          return null;
        }
      },
      saveConfig(nextHost, nextPort) {
        if (!configUrl || !nextHost) return Promise.resolve(false);
        return fetch(configUrl, {
          method: "POST",
          headers: {
            Accept: "application/json",
            "Content-Type": "application/json",
            "X-CSRFToken": getCsrfToken(),
          },
          credentials: "same-origin",
          body: JSON.stringify({
            host: nextHost,
            port: nextPort || 9100,
          }),
        })
          .then((response) => response.json().catch(() => ({})))
          .then((data) => Boolean(data?.ok))
          .catch(() => false);
      },
      async isSupported() {
        return true;
      },
      async scan(card, options = {}) {
        const inputHost = card?.querySelector("[data-printer-wifi-host]");
        const inputPort = card?.querySelector("[data-printer-wifi-port]");
        if (!scanUrl) {
          throw new Error("Printer scan URL is missing. Refresh the page.");
        }

        const controller = new AbortController();
        const timer = window.setTimeout(() => controller.abort(), 25000);
        let response;
        try {
          response = await fetch(scanUrl, {
            method: "POST",
            headers: {
              Accept: "application/json",
              "Content-Type": "application/json",
              "X-CSRFToken": getCsrfToken(),
            },
            credentials: "same-origin",
            signal: controller.signal,
            body: JSON.stringify({
              thorough: Boolean(options?.thorough),
              // Also probe the typed IP directly — it may be on a routed
              // subnet outside the server's detected /24s.
              host: String(inputHost?.value || "").trim(),
              // Automatic second pass after asking the print agent to scan —
              // tells the server not to queue another agent request.
              retry: Boolean(options?.retry),
            }),
          });
        } catch (err) {
          if (err?.name === "AbortError") {
            throw new Error(
              "Scan timed out. Keep the printer powered on the same Wi‑Fi as this PC."
            );
          }
          throw new Error("Network error while scanning for Wi‑Fi printers.");
        } finally {
          window.clearTimeout(timer);
        }

        const data = await response.json().catch(() => ({}));
        if (!response.ok || !data.ok) {
          // A hosted server reports hosted/agent flags even on failure so the
          // card can switch to the print-agent guidance.
          if (data.hosted != null) localNet.hosted = Boolean(data.hosted);
          if (data.agent != null) localNet.agent = Boolean(data.agent);
          if (data.agent_alive != null) localNet.agentAlive = Boolean(data.agent_alive);
          throw new Error(data.error || "Wi‑Fi printer scan failed.");
        }

        localNet.hosted = Boolean(data.hosted ?? localNet.hosted);
        if (data.agent != null) localNet.agent = Boolean(data.agent);
        if (data.agent_alive != null) localNet.agentAlive = Boolean(data.agent_alive);
        localNet.fromAgent = Boolean(data.from_agent);
        if (Array.isArray(data.local_ips) && data.local_ips.length) {
          localNet.ips = data.local_ips;
          localNet.networks = Array.isArray(data.networks) ? data.networks : [];
        }

        const printers = Array.isArray(data.printers) ? data.printers : [];

        if (!printers.length && data.agent_scan_pending && !options?.retried) {
          // A live print agent picks the scan request up on its next poll
          // (~2s) and reports back — wait for its report, then retry once.
          await new Promise((resolve) => window.setTimeout(resolve, 7000));
          return this.scan(card, { ...options, retried: true, retry: true });
        }

        if (!printers.length) {
          const hint = String(data.hint || "").trim();
          // Do not list USB printers under Wi‑Fi — keep channels separate.
          const err = new Error(
            hint.replace(/\s*USB POS printers were found — connect one below \(Windows print\)\./i, "").trim() ||
              "No Wi‑Fi printers found on this network. Keep the Wi‑Fi printer powered on and on the same Wi‑Fi, then scan again. For POS-80C / USB printers, use the USB channel."
          );
          err.code = "wifi_no_results";
          throw err;
        }

        return printers.map((row) => {
          const nextHost = String(row.host || "").trim();
          const nextPort = Number(row.port || 9100);
          const viaTag = row.via_agent ? " · via agent" : "";
          return {
            id: row.id || `wifi-${nextHost}:${nextPort}`,
            name: `${
              row.detail
                ? `${row.name || nextHost} · ${row.detail}`
                : row.name || `Printer ${nextHost}:${nextPort}`
            }${viaTag}`,
            host: nextHost,
            port: Number.isFinite(nextPort) && nextPort > 0 ? nextPort : 9100,
            kind: "printer",
            onSelect: () => {
              if (inputHost) inputHost.value = nextHost;
              if (inputPort) inputPort.value = String(nextPort || 9100);
            },
          };
        });
      },
      async connect(selected, card) {
        if (selected?.host) host = selected.host;
        if (selected?.port) port = selected.port;
        if (card) {
          const inputHost = card.querySelector("[data-printer-wifi-host]");
          const inputPort = card.querySelector("[data-printer-wifi-port]");
          if (selected?.host && inputHost) inputHost.value = selected.host;
          if (selected?.port && inputPort) inputPort.value = String(selected.port);
          host = (inputHost?.value || host || "").trim();
          port = Number(inputPort?.value || port || 9100);
        }
        if (!host) {
          throw new Error("Scan for a printer or enter the printer IP / host before connecting.");
        }
        if (!Number.isFinite(port) || port < 1 || port > 65535) {
          throw new Error("Enter a valid printer port (default 9100).");
        }
        if (!relayUrl) {
          throw new Error("Print relay URL is missing. Refresh the page.");
        }
        const probe = new Uint8Array([0x1b, 0x40]);
        const response = await fetch(relayUrl, {
          method: "POST",
          headers: {
            Accept: "application/json",
            "Content-Type": "application/json",
            "X-CSRFToken": getCsrfToken(),
          },
          credentials: "same-origin",
          body: JSON.stringify({
            host,
            port,
            data: bytesToBase64(probe),
          }),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || !data.ok) {
          throw new Error(data.error || `Could not reach printer at ${host}:${port}.`);
        }
        connected = true;
        viaAgent = Boolean(data.queued);
        const store = loadStore();
        const next = Session()?.markConnected
          ? Session().markConnected(store, "wifi", displayName(), {
              wifi: { host, port },
            })
          : { ...store, wifi: { host, port } };
        saveStore(next);
        // Persist as the shop default so other terminals on this Wi‑Fi pick
        // it up automatically. Fire-and-forget — printing must not wait on it.
        this.saveConfig(host, port);
        return { name: displayName(), id: `wifi-${host}:${port}` };
      },
      async disconnect({ explicit = true } = {}) {
        connected = false;
        viaAgent = false;
        if (explicit) {
          // Keep host/port in form store for convenience; session intent cleared upstream.
        }
      },
      async restore(saved) {
        const wifi = saved || loadStore().wifi || {};
        let nextHost = String(wifi.host || "").trim();
        let nextPort = Number(wifi.port || 9100);
        if (!nextHost && defaults.host) {
          // No device-local config — adopt the shop default saved server-side.
          nextHost = defaults.host;
          nextPort = defaults.port || 9100;
        }
        if (!nextHost) {
          return { ok: false, deferred: true, reason: "missing_host" };
        }
        host = nextHost;
        port = Number.isFinite(nextPort) && nextPort > 0 ? nextPort : 9100;
        if (!relayUrl) {
          relayUrl = resolvePrintRoot()?.dataset.printRelayUrl || "";
        }
        if (!relayUrl) {
          return {
            ok: false,
            deferred: true,
            reason: "missing_relay",
            name: `Wi‑Fi printer ${host}:${port}`,
          };
        }
        const probeHost = async (probeHost, probePort) => {
          const response = await fetch(relayUrl, {
            method: "POST",
            headers: {
              Accept: "application/json",
              "Content-Type": "application/json",
              "X-CSRFToken": getCsrfToken(),
            },
            credentials: "same-origin",
            body: JSON.stringify({
              host: probeHost,
              port: probePort,
              data: bytesToBase64(new Uint8Array([0x1b, 0x40])),
            }),
          });
          const data = await response.json().catch(() => ({}));
          if (!response.ok || !data.ok) {
            throw new Error(
              data.error || `Could not reach printer at ${probeHost}:${probePort}.`
            );
          }
          return data;
        };
        try {
          const data = await probeHost(host, port);
          connected = true;
          viaAgent = Boolean(data.queued);
          return { ok: true, info: { name: displayName(), id: `wifi-${host}:${port}` } };
        } catch (err) {
          connected = false;
          viaAgent = false;
          // Saved host unreachable — try the shop's server-side default in
          // case another terminal saved a newer address (DHCP re-lease).
          const defaultHost = String(defaults.host || "").trim();
          const defaultPortRaw = Number(defaults.port);
          const defaultPort =
            Number.isFinite(defaultPortRaw) && defaultPortRaw > 0
              ? defaultPortRaw
              : 9100;
          if (defaultHost && defaultHost !== host) {
            try {
              const data = await probeHost(defaultHost, defaultPort);
              host = defaultHost;
              port = defaultPort;
              connected = true;
              viaAgent = Boolean(data.queued);
              const store = loadStore();
              saveStore({ ...store, wifi: { host, port } });
              return {
                ok: true,
                info: { name: displayName(), id: `wifi-${host}:${port}` },
              };
            } catch (_) {
              /* report the saved-host failure below */
            }
          }
          host = nextHost;
          return {
            ok: false,
            deferred: true,
            reason: "unreachable",
            name: `Wi‑Fi printer ${host}:${port}`,
            error: err?.message || String(err),
          };
        }
      },
      isConnected() {
        return connected && Boolean(host);
      },
      getName() {
        if (this.isConnected()) return displayName();
        const saved = loadStore().wifi;
        return saved?.host ? `Wi‑Fi printer ${saved.host}:${saved.port || 9100}` : "";
      },
      getConfig() {
        return { host, port };
      },
      async print(bytes) {
        if (!this.isConnected()) {
          throw new Error("Wi‑Fi printer is not connected.");
        }
        const response = await fetch(relayUrl, {
          method: "POST",
          headers: {
            Accept: "application/json",
            "Content-Type": "application/json",
            "X-CSRFToken": getCsrfToken(),
          },
          credentials: "same-origin",
          body: JSON.stringify({
            host,
            port,
            data: bytesToBase64(bytes),
          }),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || !data.ok) {
          throw new Error(data.error || "Wi‑Fi print relay failed.");
        }
      },
    };
  };

  const drivers = {};
  const CHANNELS = ["bluetooth", "usb", "wifi"];
  for (const channel of CHANNELS) {
    if (channel === "bluetooth") drivers[channel] = createBluetoothDriver();
    else if (channel === "usb") drivers[channel] = createUsbDriver();
    else drivers[channel] = createWifiDriver();
  }

  const connection = {
    activeChannel: "",
    name: "",
    restoring: false,
    lastRestoreError: "",
  };

  const listeners = new Set();
  let reconnectTimer = null;
  let restoreAttempt = 0;

  const emit = () => {
    const snapshot = window.RichcomPrinter.getStatus();
    listeners.forEach((fn) => {
      try {
        fn(snapshot);
      } catch (_) {
        /* ignore */
      }
    });
  };

  const setConnected = (channel, name) => {
    restoreAttempt = 0;
    connection.activeChannel = channel;
    connection.name = name || CHANNEL_META[channel]?.label || channel;
    connection.restoring = false;
    connection.lastRestoreError = "";
    const store = loadStore();
    const next = Session()?.markConnected
      ? Session().markConnected(store, channel, connection.name)
      : { ...store, activeChannel: channel, name: connection.name, wantConnected: true };
    saveStore(next);
    emit();
  };

  const clearConnected = ({ explicit = false, channel = "" } = {}) => {
    if (
      channel &&
      connection.activeChannel &&
      connection.activeChannel !== channel &&
      !explicit
    ) {
      return;
    }
    if (explicit) {
      const store = loadStore();
      const next = Session()?.markExplicitDisconnect
        ? Session().markExplicitDisconnect(store)
        : { ...store, wantConnected: false };
      delete next.activeChannel;
      delete next.name;
      delete next.transportLostAt;
      saveStore(next);
      connection.activeChannel = "";
      connection.name = "";
      connection.restoring = false;
      connection.lastRestoreError = "";
      emit();
      return;
    }
    // Non-explicit: keep persisted intent; only clear live in-memory if matching.
    if (!channel || connection.activeChannel === channel) {
      // Keep connection.activeChannel so UI can show "Reconnecting…"
      connection.restoring = true;
      const store = loadStore();
      const next = Session()?.markTransportLost
        ? Session().markTransportLost(store, channel || connection.activeChannel)
        : store;
      saveStore(next);
      emit();
    }
  };

  const scheduleReconnect = (reason = "transport") => {
    if (pageUnloading) return;
    // Pause while the tab is hidden — the visibilitychange listener re-arms
    // the loop as soon as the user comes back.
    if (document.visibilityState === "hidden") return;
    if (reconnectTimer) window.clearTimeout(reconnectTimer);
    const delay = Math.min(15000, 700 + restoreAttempt * 900);
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = null;
      window.RichcomPrinter?.restoreSession?.({ reason, silent: true });
    }, delay);
  };

  /**
   * Element carrying the print endpoints: the connect modal on the floor,
   * or any page root with data-print-relay-url (e.g. the receipts page).
   */
  const resolvePrintRoot = () =>
    document.querySelector("[data-printer-modal]") ||
    document.querySelector("[data-print-relay-url]");

  const wireWifiFromRoot = (root) => {
    drivers.wifi.setRelayUrl(root?.dataset.printRelayUrl || "");
    drivers.wifi.setScanUrl(root?.dataset.printScanUrl || "");
    drivers.wifi.setConfigUrl(root?.dataset.wifiConfigUrl || "");
    drivers.wifi.setDefaults({
      host: root?.dataset.wifiDefaultHost || "",
      port: Number(root?.dataset.wifiDefaultPort || 9100),
    });
  };

  /**
   * Adopt the shop's server-saved Wi‑Fi printer on this device.
   * A printer the user picked on this device wins; a wifi entry that came
   * from the shop default tracks the server value. Fresh devices opt into
   * the shop printer automatically; explicit disconnects are respected.
   */
  const seedWifiDefault = (root) => {
    const host = String(root?.dataset.wifiDefaultHost || "").trim();
    if (!host) return;
    const port = Number(root.dataset.wifiDefaultPort || 9100);
    const nextPort = Number.isFinite(port) && port > 0 ? port : 9100;
    const store = loadStore();
    const applied = store.wifiServerDefault || null;
    const localHost = String(store.wifi?.host || "").trim();

    const localIsDefault = !localHost || (applied && applied.host === localHost);
    if (!localIsDefault) return;
    if (
      localHost === host &&
      applied &&
      Number(applied.port) === nextPort
    ) {
      return;
    }
    const fresh = !localHost && !store.activeChannel;
    const untouched = Object.keys(store).every((key) => key === "wantConnected");
    const next = {
      ...store,
      wifi: { host, port: nextPort },
      wifiServerDefault: { host, port: nextPort },
    };
    if (fresh && (untouched || store.wantConnected === true)) {
      next.activeChannel = "wifi";
      next.wantConnected = true;
    }
    saveStore(next);
  };

  window.RichcomPrinter = {
    encodeEscPos,
    browserPrint,
    browserPrintCopies,
    renderTicketHtml,
    maskReceiptForPrint,
    onChange(fn) {
      if (typeof fn === "function") listeners.add(fn);
      return () => listeners.delete(fn);
    },
    notifyDisconnected(channel) {
      // Back-compat: treat as transport loss unless page is unloading.
      this.notifyTransportLost(channel);
    },
    notifyTransportLost(channel) {
      if (pageUnloading) return;
      clearConnected({ explicit: false, channel });
      scheduleReconnect("transport_lost");
    },
    getStatus() {
      const store = loadStore();
      const channel = connection.activeChannel || store.activeChannel || "";
      const driver = channel ? drivers[channel] : null;
      const connected = Boolean(driver?.isConnected?.());
      const wantConnected = store.wantConnected !== false && Boolean(store.activeChannel);
      return {
        connected,
        channel: connected ? channel : "",
        preferredChannel: store.activeChannel || "",
        name: connected
          ? driver.getName() || connection.name || store.name || ""
          : wantConnected
            ? store.name || connection.name || ""
            : "",
        usesBrowserPrint: Boolean(
          driver?.usesBrowserPrint?.() ||
            // A saved USB session defaults to "Windows printer" mode even
            // before restore runs — report the dialog path so callers can
            // batch copies into one print job.
            (channel === "usb" && store.usb?.printMode !== "raw")
        ),
        wantConnected,
        restoring: Boolean(connection.restoring) && wantConnected && !connected,
        lastRestoreError: connection.lastRestoreError || "",
        channels: CHANNELS.slice(),
      };
    },
    getDriver(channel) {
      return drivers[channel] || null;
    },
    async scan(channel, card, options = {}) {
      const driver = drivers[channel];
      if (!driver) throw new Error("Unknown print channel.");
      return driver.scan(card, options);
    },
    async connect(channel, selected, card) {
      const driver = drivers[channel];
      if (!driver) throw new Error("Unknown print channel.");
      if (channel === "wifi") {
        wireWifiFromRoot(resolvePrintRoot());
      }
      const info = await driver.connect(selected, card);
      for (const other of CHANNELS) {
        if (other === channel) continue;
        try {
          await drivers[other].disconnect({ explicit: false });
        } catch (_) {
          /* ignore */
        }
      }
      setConnected(channel, info?.name || CHANNEL_META[channel].label);
      return info;
    },
    async disconnect(channel) {
      const store = loadStore();
      const target = channel || connection.activeChannel || store.activeChannel;
      if (!target) return;
      if (reconnectTimer) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      await drivers[target]?.disconnect?.({ explicit: true });
      clearConnected({ explicit: true, channel: target });
    },
    async restoreSession({ reason = "boot", silent = false, enabledChannels = null } = {}) {
      if (pageUnloading) return { ok: false, skipped: true };
      const store = loadStore();
      const enabled =
        enabledChannels ||
        String(resolvePrintRoot()?.dataset.printChannels || "")
          .split(",")
          .map((v) => v.trim())
          .filter(Boolean);
      const plan = Session()?.restorePlan
        ? Session().restorePlan(store, enabled.length ? enabled : CHANNELS)
        : null;
      const channel = plan?.channel || store.activeChannel || "";
      if (!channel || (plan && plan.action === "none")) {
        connection.restoring = false;
        return { ok: false, skipped: true };
      }
      if (drivers[channel]?.isConnected?.()) {
        setConnected(channel, drivers[channel].getName() || store.name || channel);
        return { ok: true, channel, restored: true, already: true };
      }

      connection.restoring = true;
      connection.activeChannel = channel;
      connection.name = store.name || CHANNEL_META[channel]?.label || channel;
      emit();

      if (channel === "wifi") {
        wireWifiFromRoot(resolvePrintRoot());
      }

      let result = { ok: false };
      try {
        if (plan?.action === "restore_local" || plan?.action === "reconnect" || !plan) {
          const target =
            plan?.target ||
            (channel === "wifi"
              ? store.wifi
              : channel === "usb"
                ? store.usb
                : store.bluetooth);
          result = (await drivers[channel].restore?.(target)) || { ok: false };
        } else if (plan?.action === "needs_setup") {
          result = { ok: false, deferred: true, reason: "needs_setup" };
        }
      } catch (err) {
        result = { ok: false, deferred: true, error: err?.message || String(err) };
      }

      if (result.ok) {
        restoreAttempt = 0;
        setConnected(channel, result.info?.name || store.name || channel);
        return { ok: true, channel, restored: true, reason };
      }

      connection.restoring = Boolean(result.deferred);
      connection.lastRestoreError = result.error || result.reason || "";
      emit();
      restoreAttempt += 1;
      // Keep probing on a capped (~15s) interval until the printer rejoins
      // the network or the user explicitly disconnects.
      if (result.deferred) {
        scheduleReconnect(silent ? reason : "retry");
      }
      return { ok: false, channel, deferred: Boolean(result.deferred), result };
    },
    async ensureConnected(channel) {
      const status = this.getStatus();
      const target = channel || status.preferredChannel || status.channel;
      if (status.connected && (!channel || status.channel === channel)) {
        return true;
      }
      if (!status.wantConnected) return false;
      const restored = await this.restoreSession({ reason: "ensure", silent: true });
      return Boolean(restored?.ok) && this.getStatus().connected;
    },
    async print(channel, text, qr = null, styleOverride = null, ticket = null) {
      const store = loadStore();
      const target = channel || connection.activeChannel || store.activeChannel;
      let driver = drivers[target];
      if (!driver || !driver.isConnected()) {
        const ok = await this.ensureConnected(target);
        driver = drivers[target];
        if (!ok || !driver?.isConnected()) {
          throw new Error("No printer connected for this channel.");
        }
      }
      if (driver.usesBrowserPrint?.()) {
        await browserPrint(
          text,
          qr,
          CHANNEL_META[target]?.label || target.toUpperCase(),
          styleOverride,
          ticket
        );
        return true;
      }
      const prepared = maskReceiptForPrint(text, ticket);
      const bytes = await encodeEscPos(
        prepared.text,
        qr,
        styleOverride,
        prepared.ticket || ticket
      );
      try {
        await withTimeout(
          driver.print(bytes),
          20000,
          "Print timed out. Disconnect, reconnect, then try Test print again."
        );
      } catch (err) {
        // A failed direct write means the device dropped off — drop the
        // driver's connected flag and let the auto-reconnect loop recover it.
        try {
          await driver.disconnect?.({ explicit: false });
        } catch (_) {
          /* ignore */
        }
        this.notifyTransportLost(target);
        throw err;
      }
      return true;
    },
    canAutoPrint(channel) {
      const status = this.getStatus();
      if (status.connected && (!channel || status.channel === channel)) {
        return true;
      }
      // Not live yet — still report printable when a saved session wants this
      // channel: print() re-probes and reconnects on demand.
      return Boolean(
        status.wantConnected &&
          status.preferredChannel &&
          (!channel || status.preferredChannel === channel)
      );
    },
    /**
     * Print a receipt payload (sale / supplier / expense).
     * Tries the connected thermal channel, then browser print.
     */
    async printReceipt({
      text = "",
      channel = "",
      qr = null,
      fontStyle = null,
      ticket = null,
      paperWidth = "",
    } = {}) {
      const styleOverride =
        fontStyle && typeof fontStyle === "object"
          ? {
              ...fontStyle,
              ...(paperWidth === "58" || paperWidth === "80"
                ? { paper_width: paperWidth }
                : {}),
            }
          : paperWidth === "58" || paperWidth === "80"
            ? { paper_width: paperWidth }
            : null;
      const qrPayload = {
        payload: qr?.payload || qr?.url || "",
        label: qr?.label || "",
        ready: Boolean(qr?.ready),
        image_data_url: qr?.image_data_url || "",
      };
      const status = this.getStatus();
      const targetChannel =
        (status.connected && status.channel) || channel || status.preferredChannel || "";

      if (text && this.canAutoPrint(targetChannel)) {
        try {
          await this.print(targetChannel, text, qrPayload, styleOverride, ticket);
          return { ok: true, via: targetChannel || "printer" };
        } catch (_) {
          /* fall through to browser print */
        }
      }

      // Wi‑Fi / Bluetooth print straight to the paired device — the browser
      // print dialog is only a fallback for USB (Windows printer) mode.
      if (targetChannel === "wifi" || targetChannel === "bluetooth") {
        return { ok: false, via: "" };
      }

      if (typeof browserPrint === "function" && text) {
        try {
          await browserPrint(
            text,
            qrPayload,
            "Receipt",
            styleOverride,
            ticket
          );
          return { ok: true, via: "browser" };
        } catch (_) {
          /* fall through */
        }
      }
      return { ok: false, via: "" };
    },
    async printTestPage(channel) {
      const status = this.getStatus();
      const target = channel || status.channel || status.preferredChannel;
      if (!target) {
        throw new Error("Connect a printer before running a test print.");
      }
      await this.ensureConnected(target);
      if (!this.getStatus().connected) {
        throw new Error("Connect a printer before running a test print.");
      }
      const live = this.getStatus();
      const when = new Date().toLocaleString();
      const name = live.name || CHANNEL_META[target]?.label || target;
      const modeNote = live.usesBrowserPrint
        ? "Mode    : Windows print queue"
        : "Mode    : Raw device (no Windows queue)";
      const text = [
        "PRINTER TEST PAGE",
        "========================",
        `Channel : ${CHANNEL_META[target]?.label || target}`,
        `Printer : ${name}`,
        modeNote,
        `Time    : ${when}`,
        "------------------------",
        "If you can read this,",
        "the printer is connected",
        "and ready for receipts.",
        "========================",
      ].join("\n");
      await this.print(target, text);
      return true;
    },
  };

  const bindUi = () => {
    const root = resolvePrintRoot();
    if (root) {
      wireWifiFromRoot(root);
      seedWifiDefault(root);
    }

    const modal = document.querySelector("[data-printer-modal]");
    if (!modal) {
      // Pages without the connect modal (receipts, etc.) — restore the saved
      // or shop-default Wi‑Fi printer in the background so reprints can use it.
      if (root && String(root.dataset.printRelayUrl || "")) {
        const channels = String(root.dataset.printChannels || "")
          .split(",")
          .map((v) => v.trim())
          .filter(Boolean);
        window.RichcomPrinter.restoreSession({
          reason: "boot",
          enabledChannels: channels.length ? channels : undefined,
        });
      }
      return;
    }

    const enabled = String(modal.dataset.printChannels || "")
      .split(",")
      .map((v) => v.trim())
      .filter(Boolean);

    const badgeState = (badge) => {
      const key = String(badge || "idle").toLowerCase();
      if (key === "connected") return "connected";
      if (key === "error") return "error";
      if (key === "scanning") return "scanning";
      if (key === "connecting") return "connecting";
      if (key === "found") return "found";
      return "idle";
    };

    const setCardState = (card, { badge, status, hint, connected, showDisconnect }) => {
      const badgeEl = card.querySelector("[data-printer-badge]");
      const statusEl = card.querySelector("[data-printer-status]");
      const hintEl = card.querySelector("[data-printer-hint]");
      const connectBtn = card.querySelector("[data-printer-connect]");
      const testBtn = card.querySelector("[data-printer-test]");
      const disconnectBtn = card.querySelector("[data-printer-disconnect]");
      const state = badgeState(badge);
      if (badgeEl) {
        badgeEl.textContent = badge;
        badgeEl.dataset.state = state;
      }
      if (statusEl) statusEl.textContent = status;
      if (hintEl) hintEl.textContent = hint || "";
      card.classList.toggle("is-connected", Boolean(connected));
      card.classList.toggle("is-error", state === "error");
      if (connectBtn) connectBtn.hidden = Boolean(connected);
      if (testBtn) {
        testBtn.hidden = !connected;
        testBtn.disabled = false;
      }
      if (disconnectBtn) disconnectBtn.hidden = !(connected || showDisconnect);
    };

    const renderDevices = (card, devices) => {
      const list = card.querySelector("[data-printer-devices]");
      if (!list) return;
      list.innerHTML = "";
      if (!devices?.length) {
        list.hidden = true;
        return;
      }
      list.hidden = false;
      devices.forEach((device, index) => {
        const li = document.createElement("li");
        li.className = "printer-device-item";
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "printer-device-btn";
        btn.textContent = device.name || `Printer ${index + 1}`;
        btn.addEventListener("click", async () => {
          const channel = card.dataset.printerChannel;
          if (typeof device.onSelect === "function") {
            device.onSelect();
          } else if (device.host) {
            const hostInput = card.querySelector("[data-printer-wifi-host]");
            const portInput = card.querySelector("[data-printer-wifi-port]");
            if (hostInput) hostInput.value = device.host;
            if (portInput) portInput.value = String(device.port || 9100);
          }
          try {
            setCardState(card, {
              badge: "Connecting",
              status: `Connecting to ${device.name}…`,
              hint: "",
              connected: false,
            });
            await window.RichcomPrinter.connect(channel, device, card);
            refreshAll();
          } catch (err) {
            setCardState(card, {
              badge: "Error",
              status: "Not connected",
              hint: err?.message || "Could not connect.",
              connected: false,
            });
          }
        });
        li.appendChild(btn);
        list.appendChild(li);
      });
    };

    const refreshWifiNetLine = (card) => {
      const netEl = card?.querySelector("[data-printer-wifi-network]");
      if (!netEl) return;
      const net = drivers.wifi.getLocalNet();
      if (net.hosted) {
        netEl.textContent = !net.agent
          ? "Hosted server — Wi‑Fi printing goes through the shop's print agent. Set it up under Shop settings → Receipt → Cloud print agent, then enter the printer's LAN IP and Connect."
          : net.fromAgent
            ? "Hosted server — listed printers were found on the shop's Wi‑Fi by your print agent. Tap one to connect."
            : net.agentAlive
              ? "Print agent online — no Wi‑Fi printers found on the shop network yet. Enter the printer IP and Connect."
              : "Print agent not reporting — start the latest print_agent.py on the shop PC (it scans about once a minute), or enter the printer IP and Connect.";
        netEl.hidden = false;
        return;
      }
      if (!net.ips.length && !net.networks.length) {
        netEl.hidden = true;
        netEl.textContent = "";
        return;
      }
      const parts = [];
      if (net.ips.length) parts.push(`this PC ${net.ips.join(" / ")}`);
      if (net.networks.length) parts.push(`network ${net.networks.join(", ")}`);
      netEl.textContent =
        `Same Wi‑Fi check — ${parts.join(" · ")}. Join the printer to this network.` +
        (net.agent
          ? " Printers your print agent finds on other shop networks are listed too (“via agent”)."
          : "");
      netEl.hidden = false;
    };

    const refreshAll = () => {
      const status = window.RichcomPrinter.getStatus();
      enabled.forEach((channel) => {
        const card = modal.querySelector(`[data-printer-channel="${channel}"]`);
        if (!card) return;
        const connected = status.connected && status.channel === channel;
        const preferred = status.wantConnected && status.preferredChannel === channel;
        let hint = "";
        let badge = "Idle";
        let statusText = "Not connected";
        if (connected) {
          badge = "Connected";
          statusText = status.name || `${CHANNEL_META[channel].label} connected`;
          hint = status.usesBrowserPrint
            ? "Ready — Test print opens the Windows dialog and uses the Print Queue."
            : "Ready — raw ESC/POS (does not appear in the Windows Print Queue).";
        } else if (preferred && status.restoring) {
          badge = "Connecting";
          statusText = status.name || `Reconnecting ${CHANNEL_META[channel].label}…`;
          hint =
            status.lastRestoreError ||
            "Restoring previous printer session after refresh…";
        } else if (preferred) {
          badge = "Idle";
          statusText = status.name || "Saved — tap Connect if auto-reconnect needs help";
          hint =
            status.lastRestoreError ||
            "Session remembered. Auto-reconnect runs in the background.";
        }
        setCardState(card, {
          badge,
          status: statusText,
          hint,
          connected,
          showDisconnect: preferred,
        });
      });
      const global = modal.querySelector("[data-printer-global-status]");
      if (global) {
        if (status.connected) {
          const via = CHANNEL_META[status.channel]?.label || status.channel;
          global.textContent = status.usesBrowserPrint
            ? `Connected via ${via}: ${status.name}. Jobs go through the Windows Print Queue.`
            : `Connected via ${via}: ${status.name}. Raw mode — no Windows Print Queue entry.`;
        } else if (status.wantConnected && status.restoring) {
          global.textContent = `Reconnecting ${
            CHANNEL_META[status.preferredChannel]?.label || "printer"
          }… Session survives page refresh until you disconnect.`;
        } else if (status.wantConnected) {
          global.textContent =
            "Printer session saved. Auto-reconnect will keep trying until you disconnect.";
        } else {
          global.textContent =
            "Auto-print runs after a validated checkout when items are in the cart and a printer is connected.";
        }
      }
      if (window.lucide?.createIcons) window.lucide.createIcons();
    };

    const openConnectPrinterModal = () => {
      modal.hidden = false;
      document.body.classList.add("workspace-modal-open");
      // Clear stale scan lists so old USB fallback results never linger under Wi‑Fi.
      modal.querySelectorAll("[data-printer-devices]").forEach((list) => {
        list.innerHTML = "";
        list.hidden = true;
      });
      refreshAll();
      if (window.lucide?.createIcons) window.lucide.createIcons();
    };

    document.addEventListener("click", (event) => {
      const trigger = event.target.closest?.(`[data-modal-open="connect-printer"]`);
      if (!trigger) return;
      event.preventDefault();
      openConnectPrinterModal();
    });

    modal.querySelectorAll("[data-printer-close], [data-modal-close]").forEach((el) => {
      el.addEventListener("click", () => {
        modal.hidden = true;
        const anyOpen = document.querySelector(".workspace-modal:not([hidden])");
        document.body.classList.toggle("workspace-modal-open", Boolean(anyOpen));
      });
    });

    window.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || modal.hidden) return;
      modal.hidden = true;
      const anyOpen = document.querySelector(".workspace-modal:not([hidden])");
      document.body.classList.toggle("workspace-modal-open", Boolean(anyOpen));
    });

    for (const channel of enabled) {
      const card = modal.querySelector(`[data-printer-channel="${channel}"]`);
      if (!card) continue;

      const runScan = async (thorough = false) => {
        const deepBtn = card.querySelector("[data-printer-scan-deep]");
        try {
          if (deepBtn) deepBtn.hidden = true;
          setCardState(card, {
            badge: "Scanning",
            status:
              channel === "wifi"
                ? "Scanning Wi‑Fi for printers…"
                : "Scanning for printers…",
            hint:
              channel === "wifi"
                ? thorough
                  ? "Deep scan — sweeping the whole subnet for printer ports."
                  : "Checking live devices only (fast)."
                : "Pick a device when prompted.",
            connected: false,
          });
          const devices = await window.RichcomPrinter.scan(channel, card, { thorough });
          renderDevices(card, devices);
          refreshWifiNetLine(card);

          const connectFound = async (device) => {
            if (typeof device.onSelect === "function") device.onSelect();
            await window.RichcomPrinter.connect(channel, device, card);
            renderDevices(card, []);
            refreshAll();
            const hintEl = card.querySelector("[data-printer-hint]");
            if (hintEl) hintEl.textContent = "Connected. Use Test print to confirm.";
          };

          const shouldAutoConnect =
            devices.length === 1 &&
            (channel === "wifi" || channel === "bluetooth");

          setCardState(card, {
            badge: shouldAutoConnect ? "Connecting" : "Found",
            status: shouldAutoConnect
              ? `Connecting to ${devices[0]?.name || "printer"}…`
              : channel === "wifi"
                ? `${devices.length} Wi‑Fi printer${devices.length === 1 ? "" : "s"} found`
                : devices[0]?.name || "Device found",
            hint: shouldAutoConnect
              ? channel === "bluetooth"
                ? "Paired — connecting automatically…"
                : "Connecting to the Wi‑Fi printer…"
              : channel === "wifi"
                ? "Tap a Wi‑Fi printer to connect."
                : "Select a device or press Connect.",
            connected: false,
          });

          // Bluetooth after pairing, or a single Wi‑Fi result → connect immediately.
          if (shouldAutoConnect) {
            try {
              await connectFound(devices[0]);
            } catch (connectErr) {
              setCardState(card, {
                badge: "Error",
                status: "Not connected",
                hint: connectErr?.message || "Could not connect.",
                connected: false,
              });
            }
          }

          if (channel === "wifi" && !shouldAutoConnect) {
            card.querySelectorAll(".printer-device-btn").forEach((btn, index) => {
              const device = devices[index];
              if (!device) return;
              const clone = btn.cloneNode(true);
              btn.parentNode.replaceChild(clone, btn);
              clone.addEventListener("click", async () => {
                try {
                  setCardState(card, {
                    badge: "Connecting",
                    status: `Connecting to ${device.name}…`,
                    hint: "",
                    connected: false,
                  });
                  await connectFound(device);
                } catch (connectErr) {
                  setCardState(card, {
                    badge: "Error",
                    status: "Not connected",
                    hint: connectErr?.message || "Could not connect.",
                    connected: false,
                  });
                }
              });
            });
          }
        } catch (err) {
          renderDevices(card, []);
          refreshWifiNetLine(card);
          if (
            deepBtn &&
            channel === "wifi" &&
            err?.code === "wifi_no_results" &&
            !drivers.wifi.getLocalNet().hosted
          ) {
            deepBtn.hidden = false;
          }
          setCardState(card, {
            badge: "Error",
            status: "Not connected",
            hint: err?.message || "Scan failed.",
            connected: false,
          });
        }
      };

      card
        .querySelector("[data-printer-scan]")
        ?.addEventListener("click", () => runScan(false));
      card
        .querySelector("[data-printer-scan-deep]")
        ?.addEventListener("click", () => runScan(true));

      card.querySelector("[data-printer-connect]")?.addEventListener("click", async () => {
        try {
          setCardState(card, {
            badge: "Connecting",
            status: "Connecting…",
            hint: "",
            connected: false,
          });
          let selected = null;
          if (channel === "wifi") {
            const host = card.querySelector("[data-printer-wifi-host]")?.value?.trim();
            const port = Number(card.querySelector("[data-printer-wifi-port]")?.value || 9100);
            if (!host) {
              throw new Error(
                "Enter the Wi‑Fi printer IP first (or tap Scan). USB POS printers use the USB channel."
              );
            }
            selected = {
              id: `wifi-${host}:${port}`,
              name: `Wi‑Fi printer ${host}:${port}`,
              host,
              port,
            };
          } else if (channel === "usb") {
            const usbMode =
              card.querySelector("[data-printer-usb-mode]")?.value || "system";
            if (usbMode === "system") {
              selected = {
                id: "usb-windows",
                name: "Windows USB printer",
                kind: "system",
              };
            }
          }
          await window.RichcomPrinter.connect(channel, selected, card);
          renderDevices(card, []);
          refreshAll();
          const hintEl = card.querySelector("[data-printer-hint]");
          if (hintEl) {
            hintEl.textContent =
              channel === "usb"
                ? "Connected. Click Test print and choose your POS printer in Windows."
                : "Connected. Click Test print to confirm.";
          }
        } catch (err) {
          setCardState(card, {
            badge: "Error",
            status: "Not connected",
            hint: err?.message || "Connect failed.",
            connected: false,
          });
        }
      });

      card.querySelector("[data-printer-disconnect]")?.addEventListener("click", async () => {
        try {
          await window.RichcomPrinter.disconnect(channel);
        } catch (_) {
          /* ignore */
        }
        renderDevices(card, []);
        refreshAll();
      });

      card.querySelector("[data-printer-test]")?.addEventListener("click", async () => {
        const testBtn = card.querySelector("[data-printer-test]");
        const hintEl = card.querySelector("[data-printer-hint]");
        try {
          if (testBtn) testBtn.disabled = true;
          if (hintEl) hintEl.textContent = "Sending test page…";
          await window.RichcomPrinter.printTestPage(channel);
          const status = window.RichcomPrinter.getStatus();
          if (hintEl) {
            hintEl.textContent = status.usesBrowserPrint
              ? "Windows print dialog opened — choose your USB printer. It should appear in Print Queue."
              : "Raw test bytes sent (will not show in Windows Print Queue). Check the printer paper.";
          }
        } catch (err) {
          if (hintEl) {
            hintEl.textContent = err?.message || "Test print failed.";
          }
        } finally {
          if (testBtn) testBtn.disabled = false;
          if (window.lucide?.createIcons) window.lucide.createIcons();
        }
      });

      const usbModeSelect = card.querySelector("[data-printer-usb-mode]");
      const baudWrap = card.querySelector("[data-printer-usb-baud-wrap]");
      const syncUsbModeUi = () => {
        if (!usbModeSelect || !baudWrap) return;
        baudWrap.hidden = usbModeSelect.value !== "raw";
      };
      usbModeSelect?.addEventListener("change", syncUsbModeUi);
      syncUsbModeUi();
    }

    const store = loadStore();
    const wifiSeed = store.wifi?.host ? store.wifi : drivers.wifi.getDefaults();
    if (wifiSeed?.host) {
      const wifiCard = modal.querySelector('[data-printer-channel="wifi"]');
      const hostInput = wifiCard?.querySelector("[data-printer-wifi-host]");
      const portInput = wifiCard?.querySelector("[data-printer-wifi-port]");
      if (hostInput) hostInput.value = wifiSeed.host;
      if (portInput) portInput.value = String(wifiSeed.port || 9100);
    }

    // Pull the shop's saved printer + this server's network so the Wi‑Fi card
    // can show the same‑Wi‑Fi check without running a full scan first.
    drivers.wifi
      .fetchConfig()
      .then(() => {
        const wifiCard = modal.querySelector('[data-printer-channel="wifi"]');
        if (!wifiCard) return;
        const nextDefaults = drivers.wifi.getDefaults();
        const hostInput = wifiCard.querySelector("[data-printer-wifi-host]");
        const portInput = wifiCard.querySelector("[data-printer-wifi-port]");
        if (!loadStore().wifi?.host && nextDefaults.host) {
          if (hostInput && !hostInput.value) hostInput.value = nextDefaults.host;
          if (portInput && nextDefaults.port !== 9100) {
            portInput.value = String(nextDefaults.port);
          }
        }
        refreshWifiNetLine(wifiCard);
      })
      .catch(() => {});
    if (store.usb) {
      const usbCard = modal.querySelector('[data-printer-channel="usb"]');
      const modeSelect = usbCard?.querySelector("[data-printer-usb-mode]");
      const baudSelect = usbCard?.querySelector("[data-printer-usb-baud]");
      const baudWrap = usbCard?.querySelector("[data-printer-usb-baud-wrap]");
      if (modeSelect && store.usb.printMode) {
        modeSelect.value = store.usb.printMode === "raw" ? "raw" : "system";
      }
      if (baudSelect && store.usb.baudRate) {
        baudSelect.value = String(store.usb.baudRate);
      }
      if (baudWrap && modeSelect) {
        baudWrap.hidden = modeSelect.value !== "raw";
      }
    }

    window.RichcomPrinter.onChange(refreshAll);
    refreshAll();
    window.RichcomPrinter.restoreSession({ reason: "boot", enabledChannels: enabled }).finally(
      () => {
        refreshAll();
      }
    );

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState !== "visible") return;
      const status = window.RichcomPrinter.getStatus();
      if (status.wantConnected && !status.connected) {
        window.RichcomPrinter.restoreSession({ reason: "visible", enabledChannels: enabled });
      }
    });
    window.addEventListener("online", () => {
      const status = window.RichcomPrinter.getStatus();
      if (status.wantConnected && !status.connected) {
        window.RichcomPrinter.restoreSession({ reason: "online", enabledChannels: enabled });
      }
    });
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindUi);
  } else {
    bindUi();
  }
})();
