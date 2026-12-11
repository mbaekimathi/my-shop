(() => {
  const form = document.querySelector("[data-stock-bulk-form]");
  const panel = document.querySelector("[data-stock-mode]");
  if (!form || !panel) return;

  const mode = panel.dataset.stockMode || "view";
  // Trade flows reuse the request page — trade_in needs stock-in-style
  // serial validation even though mode stays "request".
  const requestTradeFlow =
    mode === "request" ? (panel.dataset.stockTradeFlow || "").trim() : "";
  const isTradeInFlow = requestTradeFlow === "trade_in";

  const moneyLabel = (value) => {
    const n = Number(value || 0);
    if (!Number.isFinite(n)) return "0";
    return n.toLocaleString(undefined, { maximumFractionDigits: 2 });
  };

  // Pulse a cell/row after a submit-panel line click jumps to it.
  const flashStockTarget = (el) => {
    if (!el) return;
    const row = el.closest?.("[data-item-row]") || el.closest?.("tr");
    const nodes = row && row !== el ? [el, row] : [el];
    nodes.forEach((node) => {
      if (!node?.classList) return;
      node.classList.remove("is-jump-flash");
      void node.offsetWidth;
      node.classList.add("is-jump-flash");
      window.setTimeout(() => node.classList.remove("is-jump-flash"), 1600);
    });
  };

  const hostSellingPrice = (el) => {
    if (!el) return 0;
    const row = el.closest?.("[data-item-row]") || el;
    const n = Number(
      row?.getAttribute?.("data-selling-price") ||
        el.getAttribute?.("data-selling-price") ||
        0
    );
    return Number.isFinite(n) && n > 0 ? n : 0;
  };

  const highUnitBuyingLines = (ready) => {
    if ((mode !== "in" && !isTradeInFlow) || !Array.isArray(ready)) return [];
    return ready
      .map((item) => {
        const host = item.cell || item.row;
        const priceRoot =
          item.cell ||
          item.row?.querySelector?.("[data-stock-item-inputs]") ||
          item.row;
        const raw = (
          priceRoot?.querySelector?.("[data-stock-buying-price]")?.value || ""
        ).trim();
        const buy = Number(raw);
        const selling = hostSellingPrice(host) || hostSellingPrice(item.cell);
        const qty = Number(item.quantity || 0);
        if (!(buy > 0) || !(selling > 0) || buy <= selling) return null;
        return { name: item.name || "Item", buy, selling, qty };
      })
      .filter(Boolean);
  };

  const escapeConfirmText = (value) =>
    String(value || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const confirmHighUnitBuyingPrices = (ready) => {
    const high = highUnitBuyingLines(ready);
    if (!high.length) return Promise.resolve(true);

    return new Promise((resolve) => {
      const existing = document.querySelector("[data-stock-price-confirm]");
      existing?.remove();

      const root = document.createElement("div");
      root.className = "stock-price-confirm";
      root.setAttribute("data-stock-price-confirm", "");
      root.setAttribute("role", "dialog");
      root.setAttribute("aria-modal", "true");
      root.setAttribute("aria-labelledby", "stock-price-confirm-title");

      const lines = high.slice(0, 6).map((h) => {
        const unitGuess = h.qty > 1 ? h.buy / h.qty : 0;
        const hint =
          unitGuess > 0 && unitGuess <= h.selling
            ? `<small>If KSh ${escapeConfirmText(moneyLabel(h.buy))} was the total for ${h.qty}, unit ≈ KSh ${escapeConfirmText(moneyLabel(unitGuess))}</small>`
            : "";
        return `<li>
          <strong>${escapeConfirmText(h.name)}</strong>
          <span>Buy KSh ${escapeConfirmText(moneyLabel(h.buy))} · sell KSh ${escapeConfirmText(moneyLabel(h.selling))}</span>
          ${hint}
        </li>`;
      });
      const more =
        high.length > 6
          ? `<p class="stock-price-confirm__more">+${high.length - 6} more item${high.length - 6 === 1 ? "" : "s"}</p>`
          : "";

      root.innerHTML = `
        <div class="stock-price-confirm__backdrop" data-stock-price-confirm-dismiss></div>
        <div class="stock-price-confirm__card">
          <div class="stock-price-confirm__icon" aria-hidden="true">!</div>
          <div class="stock-price-confirm__copy">
            <h3 id="stock-price-confirm-title">Unit buy above selling</h3>
            <p>On ${high.length} item${high.length === 1 ? "" : "s"} the unit buying price is higher than the selling price. Enter the cost of <strong>one unit</strong>, not the invoice total.</p>
            <ul class="stock-price-confirm__list">${lines.join("")}</ul>
            ${more}
          </div>
          <div class="stock-price-confirm__actions">
            <button type="button" class="stock-price-confirm__btn stock-price-confirm__btn--ghost" data-stock-price-confirm-dismiss>
              Review prices
            </button>
            <button type="button" class="stock-price-confirm__btn stock-price-confirm__btn--go" data-stock-price-confirm-continue>
              Continue anyway
            </button>
          </div>
        </div>`;

      const finish = (ok) => {
        document.removeEventListener("keydown", onKey);
        root.classList.add("is-hiding");
        window.setTimeout(() => root.remove(), 180);
        resolve(ok);
      };
      const onKey = (event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          finish(false);
        }
      };

      root
        .querySelectorAll("[data-stock-price-confirm-dismiss]")
        .forEach((el) => el.addEventListener("click", () => finish(false)));
      root
        .querySelector("[data-stock-price-confirm-continue]")
        ?.addEventListener("click", () => finish(true));
      document.addEventListener("keydown", onKey);

      (document.querySelector(".workspace-frame") || document.body).appendChild(root);
      window.requestAnimationFrame(() => {
        root.classList.add("is-open");
        root.querySelector("[data-stock-price-confirm-dismiss].stock-price-confirm__btn")?.focus();
      });
    });
  };

  const navigateWithShops = () => {
    const params = new URLSearchParams();
    params.set("mode", mode);
    const current = new URLSearchParams(window.location.search);
    if (current.get("tab") === "shelf") {
      // Keep the Item stock / Shelf stock tab selection across shop changes.
      params.set("tab", "shelf");
    }
    const urlFlow = (current.get("flow") || "").trim();
    if (
      mode === "request" &&
      (urlFlow === "trade_out" || urlFlow === "trade_in")
    ) {
      // Keep the trade flow across shop changes.
      params.set("flow", urlFlow);
    }
    const shopSelect = form.querySelector("[data-stock-shop-nav]");
    const fromSelect = form.querySelector("[data-stock-from-nav]");
    if (shopSelect?.value) params.set("shop_id", shopSelect.value);
    if (mode === "request" && fromSelect?.value) {
      // Keep from shop only when it differs from requesting.
      if (!shopSelect?.value || fromSelect.value !== shopSelect.value) {
        params.set("requested_from_shop_id", fromSelect.value);
      }
    }
    window.location.assign(`${window.location.pathname}?${params.toString()}`);
  };

  form.querySelectorAll("[data-stock-shop-nav], [data-stock-from-nav]").forEach((select) => {
    select.addEventListener("change", navigateWithShops);
  });

  // Item-stock flow picker (Transfer / Trade out / Trade in) — switching
  // reloads the request page with the flow so the right columns render.
  form.querySelectorAll("[data-stock-trade-flow-pick]").forEach((radio) => {
    radio.addEventListener("change", () => {
      if (!radio.checked) return;
      const pick = String(radio.value || "").trim();
      const params = new URLSearchParams();
      params.set("mode", "request");
      const current = new URLSearchParams(window.location.search);
      if (current.get("tab") === "shelf") params.set("tab", "shelf");
      const shopSelect = form.querySelector("[data-stock-shop-nav]");
      const fromSelect = form.querySelector("[data-stock-from-nav]");
      if (shopSelect?.value) params.set("shop_id", shopSelect.value);
      if (pick === "trade_out" || pick === "trade_in") {
        params.set("flow", pick);
      } else if (fromSelect?.value) {
        params.set("requested_from_shop_id", fromSelect.value);
      }
      window.location.assign(`${window.location.pathname}?${params.toString()}`);
    });
  });

  form.querySelectorAll("[data-stock-action-nav]").forEach((select) => {
    select.addEventListener("change", () => {
      if (select.value) window.location.assign(select.value);
    });
  });

  const filterRoot = form.querySelector("[data-stock-shop-filter]");
  if (filterRoot && (mode === "in" || mode === "out")) {
    const allBox = filterRoot.querySelector("[data-stock-shop-filter-all]");
    const applyBtn = filterRoot.querySelector("[data-stock-shop-filter-apply]");
    const hidden = filterRoot.querySelector("[data-stock-filter-shop-ids]");
    const boxes = () => [
      ...filterRoot.querySelectorAll("[data-stock-shop-filter-id]"),
    ];

    const syncHidden = () => {
      const selected = boxes()
        .filter((box) => box.checked)
        .map((box) => box.value);
      const allSelected =
        selected.length > 0 && selected.length === boxes().length;
      if (hidden) {
        hidden.value = allSelected || !selected.length ? "" : selected.join(",");
      }
      if (allBox) allBox.checked = allSelected || selected.length === 0;
    };

    allBox?.addEventListener("change", () => {
      if (allBox.checked) {
        boxes().forEach((box) => {
          box.checked = true;
        });
      }
      syncHidden();
    });

    boxes().forEach((box) => {
      box.addEventListener("change", () => {
        const selected = boxes().filter((item) => item.checked);
        if (!selected.length) {
          box.checked = true;
        }
        if (allBox) {
          allBox.checked = boxes().every((item) => item.checked);
        }
        syncHidden();
      });
    });

    applyBtn?.addEventListener("click", () => {
      syncHidden();
      const params = new URLSearchParams();
      params.set("mode", mode);
      const ids = String(hidden?.value || "")
        .split(",")
        .map((part) => part.trim())
        .filter(Boolean);
      ids.forEach((id) => params.append("shop_id", id));
      window.location.assign(`${window.location.pathname}?${params.toString()}`);
    });

    syncHidden();
  }

  if (mode === "view") return;
  // Requisition lines post natively — no bulk in/out/request machinery.
  if (mode === "requisition" || mode === "requisitions") return;

  const serialCheckUrl =
    form.getAttribute("data-serial-check-url") ||
    form.dataset.serialCheckUrl ||
    "";
  const SERIAL_CHECK_MIN_LEN = 3;
  const SERIAL_CHECK_DEBOUNCE_MS = 400;
  const SERIAL_CHECK_CACHE_TTL_MS = 5 * 60 * 1000;
  const SERIAL_CHECK_CACHE_MAX = 200;
  const serialCheckCache = new Map();
  const serialCheckTimers = new WeakMap();
  let serialCheckAbort = null;
  let serialCheckSeq = 0;

  const serialCheckCacheKey = (itemId, serial) => `${itemId}|${serial}`;

  const readSerialCheckCache = (itemId, serial) => {
    const key = serialCheckCacheKey(itemId, serial);
    const hit = serialCheckCache.get(key);
    if (!hit) return null;
    if (Date.now() - hit.ts > SERIAL_CHECK_CACHE_TTL_MS) {
      serialCheckCache.delete(key);
      return null;
    }
    // Refresh LRU order.
    serialCheckCache.delete(key);
    serialCheckCache.set(key, hit);
    return hit;
  };

  const writeSerialCheckCache = (itemId, serial, payload) => {
    const key = serialCheckCacheKey(itemId, serial);
    if (serialCheckCache.has(key)) serialCheckCache.delete(key);
    serialCheckCache.set(key, { ...payload, ts: Date.now() });
    while (serialCheckCache.size > SERIAL_CHECK_CACHE_MAX) {
      const oldest = serialCheckCache.keys().next().value;
      serialCheckCache.delete(oldest);
    }
  };

  const getSerialCheckHost = (input) => {
    if (!(input instanceof HTMLInputElement)) return null;
    return (
      input.closest(".stock-serial-row") ||
      input.closest(".stock-serial-entry-wrap")
    );
  };

  const getSerialInStockMsgTextEl = (msg) =>
    msg?.querySelector("[data-serial-in-stock-msg-text]") || msg;

  const ensureSerialCheckMessage = (host) => {
    if (!host) return null;
    let msg = host.querySelector("[data-serial-in-stock-msg]");
    if (msg && !msg.querySelector("[data-serial-in-stock-dismiss]")) {
      const previousText = (msg.textContent || "").trim();
      msg.remove();
      msg = null;
      if (previousText) host.dataset.pendingSerialInStockMsg = previousText;
    }
    if (!msg) {
      msg = document.createElement("div");
      msg.className = "stock-serial-in-stock-msg";
      msg.setAttribute("data-serial-in-stock-msg", "");
      msg.setAttribute("role", "alert");
      msg.hidden = true;
      msg.innerHTML = `<span class="stock-serial-in-stock-msg__text" data-serial-in-stock-msg-text></span>
        <button type="button" class="stock-serial-in-stock-msg__dismiss" data-serial-in-stock-dismiss aria-label="Dismiss">
          <i data-lucide="x" aria-hidden="true"></i>
        </button>`;
      host.appendChild(msg);
      window.lucide?.createIcons?.({ nodes: [msg] });
      const pending = host.dataset.pendingSerialInStockMsg || "";
      if (pending) {
        const textEl = getSerialInStockMsgTextEl(msg);
        if (textEl) textEl.textContent = pending;
        delete host.dataset.pendingSerialInStockMsg;
      }
    }
    return msg;
  };

  const dismissSerialInStockMessage = (host) => {
    if (!host) return;
    clearSerialInStockState(host);
    const input = host.querySelector(
      "[data-stock-serial-entry], [data-stock-serial-input]"
    );
    input?.focus?.({ preventScroll: true });
  };

  document.addEventListener("click", (event) => {
    const dismiss = event.target?.closest?.("[data-serial-in-stock-dismiss]");
    if (!dismiss) return;
    event.preventDefault();
    event.stopPropagation();
    const host = dismiss.closest(".stock-serial-row, .stock-serial-entry-wrap");
    dismissSerialInStockMessage(host);
  });

  const clearSerialInStockState = (host) => {
    if (!host) return;
    host.classList.remove("is-already-in-stock", "is-serial-duplicate");
    delete host.dataset.serialBlocked;
    delete host.dataset.serverInStock;
    const input = host.querySelector(
      "[data-stock-serial-entry], [data-stock-serial-input]"
    );
    if (input) delete input.dataset.serialBlocked;
    const msg = host.querySelector("[data-serial-in-stock-msg]");
    if (msg) {
      msg.hidden = true;
      const textEl = getSerialInStockMsgTextEl(msg);
      if (textEl) textEl.textContent = "";
    }
  };

  const setSerialInStockState = (host, { blocked = false, message = "" } = {}) => {
    if (!host) return;
    const input = host.querySelector(
      "[data-stock-serial-entry], [data-stock-serial-input]"
    );
    if (!blocked) {
      clearSerialInStockState(host);
      return;
    }
    host.classList.add("is-already-in-stock");
    host.dataset.serialBlocked = "1";
    if (input) input.dataset.serialBlocked = "1";
    const msg = ensureSerialCheckMessage(host);
    if (msg) {
      msg.hidden = false;
      const textEl = getSerialInStockMsgTextEl(msg);
      if (textEl) textEl.textContent = message || "Already in stock — remove";
    }
  };

  const applySerialCheckResult = (host, serial, hit) => {
    if (hit?.in_stock) {
      host.dataset.serverInStock = "1";
      const shopBit = hit.shop_name ? ` at ${hit.shop_name}` : "";
      setSerialInStockState(host, {
        blocked: true,
        message: `Already in stock${shopBit} — cannot stock in again`,
      });
      return;
    }
    clearSerialInStockState(host);
  };

  const runSerialInStockCheck = async (input, { itemId, container } = {}) => {
    if ((mode !== "in" && !isTradeInFlow) || !(input instanceof HTMLInputElement))
      return;
    const host = getSerialCheckHost(input);
    if (!host) return;
    const serial = String(input.value || "").trim().toUpperCase();

    if (!serial) {
      clearSerialInStockState(host);
      return;
    }

    const peers = [
      ...(container?.querySelectorAll(
        "[data-stock-serial-input], [data-stock-serial-entry]"
      ) || []),
    ];
    const scannedPeers = [
      ...(container?.querySelectorAll("[data-stock-serial-scanned-value]") || []),
    ];
    const isDuplicate =
      peers.some(
        (peer) =>
          peer !== input &&
          String(peer.value || "").trim().toUpperCase() === serial
      ) ||
      scannedPeers.some(
        (peer) => String(peer.textContent || "").trim().toUpperCase() === serial
      );
    if (isDuplicate) {
      host.dataset.serverInStock = "0";
      setSerialInStockState(host, {
        blocked: true,
        message: "Duplicate serial — already in this list",
      });
      host.classList.add("is-serial-duplicate");
      return;
    }

    // Wait for a meaningful value before hitting the network.
    if (serial.length < SERIAL_CHECK_MIN_LEN) {
      clearSerialInStockState(host);
      return;
    }

    if (!serialCheckUrl || !itemId) {
      clearSerialInStockState(host);
      return;
    }

    const cached = readSerialCheckCache(itemId, serial);
    if (cached) {
      applySerialCheckResult(host, serial, cached);
      return;
    }

    if (serialCheckAbort) {
      try {
        serialCheckAbort.abort();
      } catch (_err) {
        /* ignore */
      }
    }
    const controller = new AbortController();
    serialCheckAbort = controller;
    const seq = ++serialCheckSeq;

    try {
      const params = new URLSearchParams({
        item_id: String(itemId),
        serial,
      });
      const response = await fetch(`${serialCheckUrl}?${params.toString()}`, {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
        signal: controller.signal,
        cache: "no-store",
      });
      if (!response.ok) return;
      const data = await response.json().catch(() => ({}));
      if (seq !== serialCheckSeq) return;
      if (String(input.value || "").trim().toUpperCase() !== serial) return;
      const hit = (Array.isArray(data.results) ? data.results : []).find(
        (row) => row.serial === serial
      ) || { serial, in_stock: false, shop_name: "" };
      writeSerialCheckCache(itemId, serial, {
        in_stock: Boolean(hit.in_stock),
        shop_name: hit.shop_name || "",
      });
      applySerialCheckResult(host, serial, hit);
    } catch (err) {
      if (err?.name === "AbortError") return;
      /* ignore network errors while typing */
    } finally {
      if (serialCheckAbort === controller) serialCheckAbort = null;
    }
  };

  const queueSerialInStockCheck = (input, opts = {}) => {
    if (!(input instanceof HTMLInputElement)) return;
    const prev = serialCheckTimers.get(input);
    if (prev) window.clearTimeout(prev);
    const delay = opts.immediate ? 0 : SERIAL_CHECK_DEBOUNCE_MS;
    const timer = window.setTimeout(() => {
      serialCheckTimers.delete(input);
      runSerialInStockCheck(input, opts);
    }, delay);
    serialCheckTimers.set(input, timer);
  };

  const readStockRequirements = () => {
    const defaults = {
      in: { buying_price: true, supplier: true, payment_status: true },
      out: { reason: true, refund: true },
      request: { note: false },
    };
    try {
      const raw = form.getAttribute("data-stock-requirements") || "";
      if (!raw) return defaults;
      const parsed = JSON.parse(raw);
      return {
        in: { ...defaults.in, ...(parsed.in || {}) },
        out: { ...defaults.out, ...(parsed.out || {}) },
        request: { ...defaults.request, ...(parsed.request || {}) },
      };
    } catch (_err) {
      return defaults;
    }
  };
  const stockReq = readStockRequirements();

  const wrongShopModal = document.querySelector("[data-wrong-shop-modal]");
  const wrongShopModalTitle = wrongShopModal?.querySelector("#wrong-shop-modal-title");
  const wrongShopModalMessage = wrongShopModal?.querySelector("[data-wrong-shop-message]");
  const wrongShopModalDetail = wrongShopModal?.querySelector("[data-wrong-shop-detail]");
  const wrongShopModalCancelBtn = wrongShopModal?.querySelector(
    "[data-wrong-shop-cancel].btn"
  );
  const wrongShopModalConfirmBtn = wrongShopModal?.querySelector("[data-wrong-shop-confirm]");
  let wrongShopModalDefaults = null;

  const readCsrfCookie = () => {
    const raw = document.cookie
      .split("; ")
      .find((row) => row.startsWith("csrftoken="))
      ?.slice("csrftoken=".length);
    if (!raw) return "";
    try {
      return decodeURIComponent(raw);
    } catch (_) {
      return raw;
    }
  };

  const syncCsrfIntoForms = (token) => {
    if (!token) return;
    const seen = new Set();
    [
      ...form.querySelectorAll("[name=csrfmiddlewaretoken]"),
      ...document.querySelectorAll("[name=csrfmiddlewaretoken]"),
    ].forEach((input) => {
      if (seen.has(input)) return;
      seen.add(input);
      input.value = token;
    });
  };

  /** Prefer the live cookie so long-open stock forms stay in sync. */
  const getCsrf = () => {
    const cookie = readCsrfCookie();
    if (cookie) {
      syncCsrfIntoForms(cookie);
      return cookie;
    }
    return (
      form.querySelector("[name=csrfmiddlewaretoken]")?.value ||
      document.querySelector("[name=csrfmiddlewaretoken]")?.value ||
      ""
    );
  };

  const isPageExpiredError = (response, data) => {
    if (response?.status !== 403) return false;
    const msg = String(data?.error || "").toLowerCase();
    return msg.includes("page expired") || msg.includes("csrf");
  };

  const refreshCsrfViaPing = async () => {
    try {
      await fetch("/employees/api/ping/", {
        method: "GET",
        credentials: "same-origin",
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
    } catch (_) {
      /* ignore — fall through to whatever cookie/form token exists */
    }
    return getCsrf();
  };

  /** POST with live CSRF header/form sync; retry once on Page expired. */
  const postWithCsrfRetry = async (url, options = {}) => {
    const buildOptions = () => {
      const token = getCsrf();
      const headers = { ...(options.headers || {}), "X-CSRFToken": token };
      let body = options.body;
      if (body instanceof FormData && token) {
        body.set("csrfmiddlewaretoken", token);
      }
      return {
        ...options,
        headers,
        credentials: options.credentials || "same-origin",
        body,
      };
    };

    let response = await fetch(url, buildOptions());
    let data = await response.json().catch(() => ({}));
    if (isPageExpiredError(response, data)) {
      await refreshCsrfViaPing();
      response = await fetch(url, buildOptions());
      data = await response.json().catch(() => ({}));
    }
    return { response, data };
  };

  const rememberWrongShopModalDefaults = () => {
    if (wrongShopModalDefaults || !wrongShopModal) return;
    wrongShopModalDefaults = {
      title: wrongShopModalTitle?.textContent || "",
      cancel: wrongShopModalCancelBtn?.textContent || "",
      confirm: wrongShopModalConfirmBtn?.textContent || "",
    };
  };

  const restoreWrongShopModalDefaults = () => {
    if (!wrongShopModalDefaults) return;
    if (wrongShopModalTitle) wrongShopModalTitle.textContent = wrongShopModalDefaults.title;
    if (wrongShopModalCancelBtn) {
      wrongShopModalCancelBtn.textContent = wrongShopModalDefaults.cancel;
    }
    if (wrongShopModalConfirmBtn) {
      wrongShopModalConfirmBtn.textContent = wrongShopModalDefaults.confirm;
    }
  };

  const setWrongShopModalOpen = (open) => {
    if (!wrongShopModal) return;
    wrongShopModal.hidden = !open;
    const buyStockOpen = document.querySelector('[data-modal="buy-stock"]:not([hidden])');
    document.body.classList.toggle(
      "workspace-modal-open",
      open || Boolean(buyStockOpen)
    );
  };

  const confirmWrongShopAction = ({
    staffName = "",
    shopName = "this shop",
    allocatedShopNames = [],
    action = "buy",
  } = {}) =>
    new Promise((resolve) => {
      const staffLabel = staffName || "This staff member";
      const labels =
        action === "buy"
          ? {
              title: "Buying at the wrong shop",
              cancel: "Cancel purchase",
              confirm: "Confirm purchase",
            }
          : {
              title: "Selling at the wrong shop",
              cancel: "Cancel sale",
              confirm: "Confirm sale",
            };

      if (!wrongShopModal) {
        resolve(
          window.confirm(
            `${staffLabel} is not allocated to ${shopName}. Continue anyway?`
          )
        );
        return;
      }

      rememberWrongShopModalDefaults();
      if (wrongShopModalTitle) wrongShopModalTitle.textContent = labels.title;
      if (wrongShopModalCancelBtn) wrongShopModalCancelBtn.textContent = labels.cancel;
      if (wrongShopModalConfirmBtn) {
        wrongShopModalConfirmBtn.textContent = labels.confirm;
      }
      if (wrongShopModalMessage) {
        wrongShopModalMessage.innerHTML = `${staffLabel} is not allocated to <strong>${shopName}</strong>.`;
      }
      if (wrongShopModalDetail) {
        if (allocatedShopNames.length) {
          wrongShopModalDetail.hidden = false;
          wrongShopModalDetail.textContent = `Allocated shop${
            allocatedShopNames.length === 1 ? "" : "s"
          }: ${allocatedShopNames.join(", ")}.`;
        } else {
          wrongShopModalDetail.hidden = true;
          wrongShopModalDetail.textContent = "";
        }
      }

      const finish = (confirmed) => {
        setWrongShopModalOpen(false);
        restoreWrongShopModalDefaults();
        wrongShopModal.removeEventListener("click", onClick);
        window.removeEventListener("keydown", onKeydown);
        resolve(confirmed);
      };

      const onClick = (event) => {
        if (event.target.closest("[data-wrong-shop-confirm]")) {
          event.preventDefault();
          finish(true);
          return;
        }
        if (event.target.closest("[data-wrong-shop-cancel]")) {
          event.preventDefault();
          finish(false);
        }
      };

      const onKeydown = (event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          finish(false);
        }
      };

      setWrongShopModalOpen(true);
      if (window.lucide?.createIcons) window.lucide.createIcons();
      wrongShopModalConfirmBtn?.focus();
      wrongShopModal.addEventListener("click", onClick);
      window.addEventListener("keydown", onKeydown);
    });

  const ensureStaffShopAllocationConfirmed = async ({
    staffName,
    shopName,
    allocatedShopNames,
    action = "buy",
  }) => {
    return confirmWrongShopAction({
      staffName,
      shopName,
      allocatedShopNames,
      action,
    });
  };

  let submitToastTimer = null;
  const pushStockSubmitToast = (text) => {
    if (!text) return;
    let host = document.querySelector("[data-stock-submit-toast]");
    if (!host) {
      host = document.createElement("div");
      host.className = "workspace-toast";
      host.setAttribute("role", "alert");
      host.setAttribute("aria-live", "assertive");
      host.setAttribute("data-stock-submit-toast", "");
      document.querySelector(".workspace-frame")?.appendChild(host) ||
        document.body.appendChild(host);
    }
    host.classList.remove("is-hiding");
    host.innerHTML = "";
    const item = document.createElement("div");
    item.className = "workspace-toast__item workspace-toast__item--warning";
    item.innerHTML = `<span class="workspace-toast__text"></span>`;
    item.querySelector(".workspace-toast__text").textContent = text;
    host.appendChild(item);
    window.clearTimeout(submitToastTimer);
    submitToastTimer = window.setTimeout(() => {
      host.classList.add("is-hiding");
      window.setTimeout(() => {
        if (host.classList.contains("is-hiding")) host.remove();
      }, 240);
    }, 5200);
  };

  const markOptionalLabel = (el, required) => {
    if (!el) return;
    const label = el.closest("label")?.querySelector(":scope > span");
    if (!label) return;
    const base = (label.dataset.baseLabel || label.textContent || "").trim();
    if (!label.dataset.baseLabel) label.dataset.baseLabel = base.replace(/\s*\(optional\)\s*$/i, "");
    const text = label.dataset.baseLabel;
    label.textContent = required ? text : `${text} (optional)`;
    el.closest("label")?.classList.toggle("is-optional-rule", !required);
  };

  /* ── Multi-shop matrix (stock in/out/request management) ─────────────── */
  if (form.hasAttribute("data-stock-multi-shop") && (mode === "in" || mode === "out" || mode === "request")) {
    const floatRoot =
      form.querySelector("[data-stock-float]") ||
      document.querySelector("[data-stock-float]");
    const emptyEl = floatRoot?.querySelector("[data-stock-float-empty]");
    const heldEl = floatRoot?.querySelector("[data-stock-float-held]");
    const heldCountEl = floatRoot?.querySelector("[data-stock-float-held-count]");
    const linesEl = floatRoot?.querySelector("[data-stock-float-lines]");
    const totalEl = floatRoot?.querySelector("[data-stock-float-total]");
    const totalCaptionEl = floatRoot?.querySelector(
      "[data-stock-float-total-caption]"
    );
    const totalValueEl = floatRoot?.querySelector(
      "[data-stock-float-total-value]"
    );
    const clearBtn = floatRoot?.querySelector("[data-stock-float-clear]");
    const submitBtn = floatRoot?.querySelector("[data-stock-float-submit]");
    const shopLabelEl = floatRoot?.querySelector("[data-stock-float-shop-label]");
    const requestingLabelEl = floatRoot?.querySelector(
      "[data-stock-float-requesting-label]"
    );
    const requestingShopInput = form.querySelector("[data-stock-requesting-shop]");
    const applyStatus = floatRoot?.querySelector("[data-stock-float-apply-status]");
    const applyBtn = floatRoot?.querySelector("[data-stock-float-apply-btn]");
    const floatSupplierName = floatRoot?.querySelector("[data-stock-float-supplier-name]");
    const floatSupplierDial = floatRoot?.querySelector("[data-stock-float-supplier-dial]");
    const floatSupplierPhone = floatRoot?.querySelector("[data-stock-float-supplier-phone]");
    const floatSupplierId = floatRoot?.querySelector("[data-stock-float-supplier-id]");
    const floatPayment = floatRoot?.querySelector("[data-stock-float-payment]");
    const floatReason = floatRoot?.querySelector("[data-stock-float-reason]");
    const floatCustomReason = floatRoot?.querySelector("[data-stock-float-custom-reason]");
    const floatRefund = floatRoot?.querySelector("[data-stock-float-refund]");
    const floatRefundAmount = floatRoot?.querySelector("[data-stock-float-refund-amount]");
    const floatRefundAmountWrap = floatRoot?.querySelector(
      "[data-stock-float-refund-amount-wrap]"
    );
    const floatNote = floatRoot?.querySelector("[data-stock-float-note]");
    const loginCodeInput = floatRoot?.querySelector("[data-stock-float-login-code]");
    const loginStatusEl = floatRoot?.querySelector("[data-stock-float-login-status]");
    const verifyLoginUrl = form.getAttribute("data-verify-login-url") || "";
    const requiresLoginCode = Boolean(loginCodeInput);
    let loginVerified = false;
    let loginVerifySeq = 0;
    let loginVerifyTimer = null;
    const isShelfFloat = Boolean(
      floatRoot?.querySelector("[data-shelf-float-lines]")
    );
    if (!isShelfFloat) {
      markOptionalLabel(floatSupplierPhone, stockReq.in.supplier);
      markOptionalLabel(floatSupplierName, stockReq.in.supplier);
      markOptionalLabel(floatPayment, stockReq.in.payment_status);
      markOptionalLabel(floatReason, stockReq.out.reason);
      markOptionalLabel(floatRefund, stockReq.out.refund);
    }
    const serialModal = document.querySelector("[data-stock-serial-modal]");
    const serialModalEntry = serialModal?.querySelector("[data-stock-serial-modal-entry]");
    const serialModalScanned = serialModal?.querySelector("[data-stock-serial-modal-scanned]");
    const serialModalCount = serialModal?.querySelector("[data-stock-serial-modal-count]");
    const serialModalTitle = serialModal?.querySelector("[data-stock-serial-modal-title]");
    const serialModalShop = serialModal?.querySelector("[data-stock-serial-modal-shop]");
    const serialSearchUrl = form.getAttribute("data-serial-search-url") || "";
    const usesCatalogApi = panel.hasAttribute("data-stock-catalog-api");
    let catalogBusy = usesCatalogApi && panel.hasAttribute("data-stock-catalog-busy");
    let activeSerialCell = null;
    let serialSearchTimer = 0;
    let serialSearchSeq = 0;
    let requestingShopId = (requestingShopInput?.value || "").trim();
    let requestingShopName = panel.dataset.stockCatalogShopName || "";
    const requestPairLocked = panel.hasAttribute("data-stock-request-pair");
    const fromShopFixedName = panel.dataset.stockCatalogFromShopName || "";
    // "trade_out" / "trade_in" when the request page records a one-way trade
    // with a person instead of a shop-to-shop transfer.
    const tradeFlow =
      mode === "request" ? (panel.dataset.stockTradeFlow || "").trim() : "";
    const isTrade = tradeFlow === "trade_out" || tradeFlow === "trade_in";
    const isTradeIn = tradeFlow === "trade_in";
    const personNameInput = floatRoot?.querySelector(
      "[data-stock-float-person-name]"
    );
    const personPhoneInput = floatRoot?.querySelector(
      "[data-stock-float-person-phone]"
    );
    const normalizePersonPhone = (value) =>
      String(value || "")
        .replace(/\D/g, "")
        .replace(/^0+/, "")
        .slice(0, 9);
    if (mode === "request" && !requestingShopId) {
      requestingShopId =
        new URLSearchParams(window.location.search).get("shop_id") ||
        panel.dataset.stockCatalogShop ||
        "";
    }
    if (mode === "request" && requestingShopId && !requestingShopName) {
      requestingShopName = panel.dataset.stockCatalogShopName || "";
    }

    const cells = () => [
      ...panel.querySelectorAll("[data-stock-shop-cell]"),
      ...(document
        .querySelector("[data-stock-parked]")
        ?.querySelectorAll("[data-stock-shop-cell]") || []),
    ];

    const normalizePhone = (value) => String(value || "").replace(/\D/g, "").slice(0, 9);
    const setApplyStatus = (message, isError = false) => {
      if (!applyStatus) return;
      if (!message) {
        applyStatus.hidden = true;
        applyStatus.textContent = "";
        applyStatus.classList.remove("is-error", "is-ready");
        return;
      }
      applyStatus.hidden = false;
      applyStatus.textContent = message;
      applyStatus.classList.toggle("is-error", isError);
      applyStatus.classList.toggle(
        "is-ready",
        !isError && /^Ready to /i.test(String(message))
      );
    };

    const cellQty = (cell) => {
      const raw = cell.querySelector("[data-stock-qty]")?.value || "";
      const n = Number(raw);
      return Number.isFinite(n) && n > 0 ? n : 0;
    };

    const cellHasPrice = (cell) => {
      if (mode !== "in") return true;
      if (!stockReq.in.buying_price) return true;
      const raw = cell.querySelector("[data-stock-buying-price]")?.value;
      if (raw == null || String(raw).trim() === "") return false;
      const n = Number(raw);
      return Number.isFinite(n) && n >= 0;
    };

    const tracksSerial = (cell) => cell.getAttribute("data-track-serial") === "1";

    /** Qty (and buy price on stock-in) must be finished before the row pins to the top. */
    const rowReadyToPromote = (row) => {
      if (!row) return false;
      const filledCells = [
        ...row.querySelectorAll("[data-stock-shop-cell]"),
      ].filter((c) => cellQty(c) > 0);
      if (!filledCells.length) return false;
      if (mode === "in") {
        return filledCells.every((c) => cellHasPrice(c));
      }
      // Stock-out / request: qty is enough here; reason/refund live in the submit panel.
      return true;
    };

    const updateFilledGroupMeta = (section) => {
      if (!section) return;
      const count = section.querySelectorAll("[data-item-row]").length;
      const countEl = section.querySelector("[data-category-count]");
      if (countEl) countEl.textContent = String(count);
      section.hidden = count === 0;
    };

    const ensureLiveFilledTbody = () => {
      const catalogRoot = panel.querySelector("[data-stock-catalog-root]");
      if (!catalogRoot) return null;
      const wrap = catalogRoot.parentElement;
      if (!wrap) return null;

      // Keep filled rows outside the catalog root so live search cannot wipe them.
      let mount = wrap.querySelector(":scope > [data-stock-filled-mount]");
      if (!mount) {
        mount = document.createElement("div");
        mount.setAttribute("data-stock-filled-mount", "");
        wrap.insertBefore(mount, catalogRoot);
      }

      let section =
        mount.querySelector(":scope > [data-stock-filled-group]") ||
        catalogRoot.querySelector("[data-stock-filled-group]");
      if (section) {
        if (!mount.contains(section)) mount.appendChild(section);
        if (mount.firstElementChild !== section) {
          mount.insertBefore(section, mount.firstElementChild);
        }
        section.hidden = false;
        return section.querySelector("[data-stock-catalog-tbody]");
      }

      const sample =
        catalogRoot.querySelector(
          ".stock-category:not([data-stock-filled-group])"
        ) || mount.querySelector(".stock-category");
      if (!sample) return null;
      section = sample.cloneNode(true);
      section.setAttribute("data-stock-filled-group", "");
      const tbody = section.querySelector("[data-stock-catalog-tbody]");
      if (tbody) tbody.innerHTML = "";
      const title = section.querySelector(".stock-category-title");
      if (title) title.textContent = "Items with quantity";
      const countEl = section.querySelector("[data-category-count]");
      if (countEl) countEl.textContent = "0";
      mount.insertBefore(section, mount.firstElementChild);
      return tbody;
    };

    const markFilled = (cell) => {
      const filled = cellQty(cell) > 0;
      cell.classList.toggle("is-filled", filled);
      syncCellBalance(cell);
      const row = cell.closest("[data-item-row]");
      if (!row) return;
      const rowFilled = [
        ...row.querySelectorAll("[data-stock-shop-cell]"),
      ].some((c) => cellQty(c) > 0);
      row.classList.toggle("is-filled", rowFilled);
      // Only sink while typing (cleared, or incomplete after it was already pinned).
      // Promotion waits for Enter / leave-row once qty (+ buying price) are complete.
      if (!rowFilled) {
        reorderFilledRow(row);
        return;
      }
      if (
        row.closest("[data-stock-filled-group]") &&
        !rowReadyToPromote(row)
      ) {
        row.classList.remove("is-filled");
        reorderFilledRow(row);
        row.classList.add("is-filled");
      }
    };

    const syncCellBalance = (cell) => {
      const balanceEl = cell?.querySelector("[data-stock-display-balance]");
      if (!balanceEl) return;
      const current = Number(cell.dataset.itemStock || 0);
      const qty = cellQty(cell);
      if (mode === "out" && qty > 0) {
        const balance = Math.max(0, current - qty);
        balanceEl.textContent = String(balance);
        balanceEl.hidden = false;
        balanceEl.removeAttribute("aria-hidden");
        balanceEl.classList.toggle("is-empty", balance === 0);
        balanceEl.classList.add("is-projected-out");
        return;
      }
      balanceEl.textContent = "—";
      balanceEl.hidden = true;
      balanceEl.setAttribute("aria-hidden", "true");
      balanceEl.classList.remove("is-projected-out", "is-empty");
    };

    const clearLiveSearchIfUsed = () => {
      const searchInput = panel.querySelector("[data-item-search]");
      if (!searchInput) return;
      if (!String(searchInput.value || "").trim()) return;
      searchInput.value = "";
      searchInput.dispatchEvent(new Event("search", { bubbles: true }));
    };

    const focusItemSearch = () => {
      const searchInput = panel.querySelector("[data-item-search]");
      searchInput?.focus();
    };

    const promoteCompletedRow = (row, { clearSearch = true } = {}) => {
      if (!row) return false;
      row.querySelectorAll("[data-stock-shop-cell]").forEach((cell) => {
        cell.classList.toggle("is-filled", cellQty(cell) > 0);
        syncCellBalance(cell);
      });
      const rowFilled = [
        ...row.querySelectorAll("[data-stock-shop-cell]"),
      ].some((c) => cellQty(c) > 0);
      row.classList.toggle("is-filled", rowFilled);
      if (!rowFilled) {
        reorderFilledRow(row);
        return false;
      }
      if (!rowReadyToPromote(row)) return false;
      reorderFilledRow(row);
      if (clearSearch) {
        // Defer so focus can land on search before catalog reload parks rows.
        window.setTimeout(() => clearLiveSearchIfUsed(), 0);
      }
      return true;
    };

    const promoteRowAfterLeave = (row) => {
      if (!row) return;
      // Move to the top only after the user leaves AND line details are complete.
      if (promoteCompletedRow(row)) return;
      const rowFilled = [
        ...row.querySelectorAll("[data-stock-shop-cell]"),
      ].some((c) => cellQty(c) > 0);
      if (!rowFilled || mode !== "in") return;
      const missing = [...row.querySelectorAll("[data-stock-shop-cell]")].find(
        (c) => cellQty(c) > 0 && !cellHasPrice(c)
      );
      if (!missing) return;
      setApplyStatus(
        `Enter unit buying price for ${
          missing.dataset.itemName || "this item"
        } before it moves up.`,
        true
      );
    };

    const reorderFilledRow = (row) => {
      if (!row) return;
      const fromSection = row.closest(".stock-category");
      // Pin to the top group only when the line is complete (qty + buy price on in).
      if (row.classList.contains("is-filled") && rowReadyToPromote(row)) {
        const tbody = ensureLiveFilledTbody();
        if (tbody) {
          if (tbody.firstElementChild !== row) {
            tbody.insertBefore(row, tbody.firstElementChild);
          }
          updateFilledGroupMeta(tbody.closest(".stock-category"));
          if (fromSection && fromSection !== tbody.closest(".stock-category")) {
            updateFilledGroupMeta(fromSection);
          }
          return;
        }
        const fallback = row.closest("tbody");
        if (fallback && fallback.firstElementChild !== row) {
          fallback.insertBefore(row, fallback.firstElementChild);
        }
        return;
      }

      // Cleared / incomplete: leave catalog rows in place; sink only if already pinned.
      const selected = row.closest("[data-stock-filled-group]");
      if (!selected && row.classList.contains("is-filled")) return;
      const catalogRoot = panel.querySelector("[data-stock-catalog-root]");
      const home =
        catalogRoot?.querySelector(
          ".stock-category:not([data-stock-filled-group]) [data-stock-catalog-tbody]"
        ) || row.closest("tbody");
      if (home && row.parentElement !== home) {
        home.appendChild(row);
      } else if (home) {
        home.appendChild(row);
      }
      if (selected) updateFilledGroupMeta(selected);
      updateFilledGroupMeta(home?.closest?.(".stock-category"));
    };

    const collectReady = () =>
      cells()
        .map((cell) => {
          const qty = cellQty(cell);
          if (!qty) return null;
          if (mode === "request" && requestingShopId && cell.dataset.shopId !== requestingShopId) {
            return null;
          }
          return {
            cell,
            id: cell.dataset.itemId,
            name: cell.dataset.itemName || "Item",
            shopId: cell.dataset.shopId,
            shopName: cell.dataset.shopName || "Shop",
            quantity: qty,
            price: (
              cell.querySelector("[data-stock-buying-price]")?.value || ""
            ).trim(),
            cost: (cell.getAttribute("data-unit-cost") || "").trim(),
          };
        })
        .filter(Boolean);

    const floatSupplierReady = () => {
      if (mode !== "in") return false;
      const name = (floatSupplierName?.value || "").trim();
      const dial = (floatSupplierDial?.value || "").trim();
      const phone = normalizePhone(floatSupplierPhone?.value);
      const payment = (floatPayment?.value || "").trim();
      if (stockReq.in.supplier && !(name && dial && phone.length === 9)) return false;
      if (stockReq.in.payment_status && !payment) return false;
      return true;
    };

    const supplierCoreReady = () => {
      if (mode !== "in") return false;
      if (!stockReq.in.supplier) return true;
      const name = (floatSupplierName?.value || "").trim();
      const dial = (floatSupplierDial?.value || "").trim();
      const phone = normalizePhone(floatSupplierPhone?.value);
      return Boolean(name && dial && phone.length === 9);
    };

    const floatOutReady = () => {
      if (mode !== "out") return false;
      const reason = (floatReason?.value || "").trim().toLowerCase();
      const refund = (floatRefund?.value || "").trim();
      if (stockReq.out.reason && !reason) return false;
      if (reason === "custom" && !(floatCustomReason?.value || "").trim()) return false;
      if (stockReq.out.refund) {
        if (!refund) return false;
        if (refund === "yes") {
          const amount = Number(floatRefundAmount?.value);
          return (
            Number.isFinite(amount) &&
            amount > 0 &&
            Math.abs(amount - Math.round(amount * 100) / 100) < 1e-9
          );
        }
      }
      return true;
    };

    const cellHasSupplier = (cell) => {
      if (!stockReq.in.supplier && !stockReq.in.payment_status) return true;
      const name = (cell.querySelector("[data-stock-supplier-name]")?.value || "").trim();
      const phone = normalizePhone(
        cell.querySelector("[data-stock-supplier-phone]")?.value
      );
      const payment = (cell.querySelector("[data-stock-payment]")?.value || "").trim();
      const supplierOk =
        !stockReq.in.supplier || Boolean(name && phone.length === 9);
      const paymentOk = !stockReq.in.payment_status || Boolean(payment);
      return supplierOk && paymentOk;
    };

    const cellHasOutDetails = (cell) => {
      if (!stockReq.out.reason && !stockReq.out.refund) return true;
      const reason = (cell.querySelector("[data-stock-reason]")?.value || "").trim().toLowerCase();
      const refund = (cell.querySelector("[data-stock-refund]")?.value || "").trim();
      if (stockReq.out.reason && !reason) return false;
      if (reason === "custom") {
        const custom = (cell.querySelector("[data-stock-custom-reason]")?.value || "").trim();
        if (!custom) return false;
      }
      if (stockReq.out.refund) {
        if (!refund) return false;
        if (refund === "yes") {
          const amount = Number(
            cell.querySelector("[data-stock-refund-amount]")?.value
          );
          return (
            Number.isFinite(amount) &&
            amount > 0 &&
            Math.abs(amount - Math.round(amount * 100) / 100) < 1e-9
          );
        }
      }
      return true;
    };

    const syncRequestingColumn = () => {
      if (mode !== "request") return;
      if (requestingShopInput) requestingShopInput.value = requestingShopId || "";
      document.querySelectorAll("[data-stock-request-shop-header]").forEach((header) => {
        const isRequesting = requestingShopId && header.dataset.shopId === requestingShopId;
        header.classList.toggle("is-requesting", Boolean(isRequesting));
        const roleEl = header.querySelector("[data-stock-request-role]");
        if (roleEl)
          roleEl.textContent = isTrade
            ? "Trading"
            : isRequesting
              ? "Sending"
              : "To";
        if (isRequesting) requestingShopName = header.dataset.shopName || requestingShopName;
      });
      if (requestingLabelEl) {
        requestingLabelEl.textContent =
          requestingShopName || "Choose sending shop";
      }
      cells().forEach((cell) => {
        const isSending =
          requestingShopId && cell.dataset.shopId === requestingShopId;
        const isReceiving = Boolean(requestingShopId) && !isSending;
        cell.classList.toggle("is-requesting-shop", Boolean(isSending));
        cell.classList.toggle("is-receiving-shop", isReceiving);
        const qty = cell.querySelector("[data-stock-qty]");
        if (!qty) return;
        if (isReceiving) {
          qty.value = "";
          qty.disabled = true;
          qty.setAttribute("title", "This is the receiving shop");
        } else {
          qty.disabled = false;
          qty.removeAttribute("title");
        }
        markFilled(cell);
      });
    };

    const setRequestingShop = (shopId, shopName) => {
      if (mode !== "request") return;
      if (requestPairLocked) return;
      const nextId = String(shopId || "").trim();
      if (requestingShopId === nextId) {
        requestingShopId = "";
        requestingShopName = "";
      } else {
        requestingShopId = nextId;
        requestingShopName = shopName || "Shop";
      }
      syncRequestingColumn();
      renderSummary();
    };

    const canSubmit = (ready) => {
      if (!ready.length) return false;
      if (mode === "in") {
        if (!floatSupplierReady()) return false;
        if (!ready.every((item) => cellHasPrice(item.cell))) return false;
        return ready.every((item) => cellHasSupplier(item.cell));
      }
      if (mode === "request") {
        if (!requestingShopId) return false;
        if (isTradeIn && stockReq.in.supplier) {
          const personName = (personNameInput?.value || "").trim();
          if (!personName || normalizePersonPhone(personPhoneInput?.value).length !== 9) {
            return false;
          }
        }
        if (isTradeIn && stockReq.in.buying_price) {
          return ready.every((item) => {
            const raw = (
              item.cell.querySelector("[data-stock-buying-price]")?.value || ""
            ).trim();
            return Number(raw) > 0;
          });
        }
        return true;
      }
      if (!floatOutReady()) return false;
      return ready.every((item) => cellHasOutDetails(item.cell));
    };

    const stampMeta = (cell) => {
      if (mode === "request") return;
      if (mode === "in") {
        const payment = cell.querySelector("[data-stock-payment]");
        const name = cell.querySelector("[data-stock-supplier-name]");
        const phone = cell.querySelector("[data-stock-supplier-phone]");
        const dial = cell.querySelector("[data-stock-supplier-dial]");
        const supplierId = cell.querySelector("[data-stock-supplier-id]");
        if (payment) payment.value = floatPayment?.value || "";
        if (name) name.value = (floatSupplierName?.value || "").trim();
        if (dial) dial.value = floatSupplierDial?.value || "+254";
        if (phone) phone.value = normalizePhone(floatSupplierPhone?.value);
        if (supplierId) supplierId.value = floatSupplierId?.value || "";
      } else {
        const reason = cell.querySelector("[data-stock-reason]");
        const customReason = cell.querySelector("[data-stock-custom-reason]");
        const refund = cell.querySelector("[data-stock-refund]");
        const amount = cell.querySelector("[data-stock-refund-amount]");
        if (reason) reason.value = floatReason?.value || "";
        if (customReason) {
          customReason.value =
            (floatReason?.value || "").toLowerCase() === "custom"
              ? (floatCustomReason?.value || "").trim()
              : "";
        }
        if (refund) refund.value = floatRefund?.value || "";
        if (amount) {
          amount.value =
            floatRefund?.value === "yes" ? floatRefundAmount?.value || "" : "";
        }
      }
    };

    const autoApplyDetailsToReady = ({ silent = true } = {}) => {
      if (mode === "request") return 0;
      const ready = collectReady();
      if (!ready.length) return 0;
      if (mode === "in") {
        if (stockReq.in.supplier && !supplierCoreReady()) return 0;
        ready.forEach((item) => stampMeta(item.cell));
        if (!silent) {
          if (floatSupplierReady()) {
            setApplyStatus(
              `Supplier details applied to ${ready.length} item(s).`
            );
          } else if (stockReq.in.payment_status && !(floatPayment?.value || "").trim()) {
            setApplyStatus(
              "Details applied. Select payment status to submit.",
              true
            );
          } else {
            setApplyStatus(
              `Details applied to ${ready.length} item(s).`
            );
          }
        }
        return ready.length;
      }
      if (mode === "out") {
        if (
          (stockReq.out.reason || stockReq.out.refund) &&
          !floatOutReady()
        ) {
          return 0;
        }
        ready.forEach((item) => stampMeta(item.cell));
        if (!silent) {
          setApplyStatus(
            `Stock-out details applied to ${ready.length} item(s).`
          );
        }
        return ready.length;
      }
      return 0;
    };

    const revealAndFocus = (el) => {
      if (!el) return;
      if (floatRoot) {
        floatRoot.classList.remove("is-collapsed");
        floatRoot
          .querySelector("[data-stock-float-toggle]")
          ?.setAttribute("aria-expanded", "true");
      }
      try {
        el.scrollIntoView({ behavior: "smooth", block: "center", inline: "nearest" });
      } catch (_err) {
        /* ignore */
      }
      window.setTimeout(() => {
        try {
          el.focus({ preventScroll: true });
        } catch (_err) {
          el.focus?.();
        }
      }, 180);
    };

    const blockSubmit = (message, focusEl) => {
      setApplyStatus(message, true);
      pushStockSubmitToast(message);
      revealAndFocus(focusEl);
      return true;
    };


    const setLoginStatus = (message, { ok = false, error = false } = {}) => {
      if (!loginStatusEl) return;
      loginStatusEl.textContent =
        message || "Enter an active staff member’s 6-digit ID to stock in.";
      loginStatusEl.classList.toggle("is-ok", ok);
      loginStatusEl.classList.toggle("is-error", error);
    };

    const verifyLoginCode = async () => {
      if (!requiresLoginCode) return true;
      const code = (loginCodeInput?.value || "").trim();
      const current = ++loginVerifySeq;
      if (code.length < 6) {
        loginVerified = false;
        setLoginStatus(
          code.length
            ? `Enter ${6 - code.length} more digit${6 - code.length === 1 ? "" : "s"}.`
            : ""
        );
        return false;
      }
      if (!/^\d{6}$/.test(code)) {
        loginVerified = false;
        setLoginStatus("Staff ID must be exactly 6 digits.", { error: true });
        return false;
      }
      if (!verifyLoginUrl) {
        loginVerified = false;
        setLoginStatus("Verification is unavailable. Refresh and try again.", {
          error: true,
        });
        return false;
      }

      try {
        const body = new URLSearchParams({ login_code: code });
        const { response, data } = await postWithCsrfRetry(verifyLoginUrl, {
          method: "POST",
          headers: { Accept: "application/json" },
          body,
        });
        if (current !== loginVerifySeq) return false;
        if (!response.ok || !data.ok) {
          loginVerified = false;
          setLoginStatus(data.error || "Not a valid active staff ID.", {
            error: true,
          });
          return false;
        }
        loginVerified = true;
        setLoginStatus(
          `Verified: ${data.name || "staff"} (${data.employee_id || code}).`,
          { ok: true }
        );
        renderSummary();
        return true;
      } catch (_error) {
        if (current !== loginVerifySeq) return false;
        loginVerified = false;
        setLoginStatus("Could not verify staff ID. Try again.", { error: true });
        return false;
      }
    };

    const cellSerialCount = (cell) =>
      String(cell.querySelector("[data-stock-serials]")?.value || "")
        .split(/[\n,]+/)
        .map((part) => part.trim())
        .filter(Boolean).length;

    const focusFirstIncomplete = (ready) => {
      if (catalogBusy || panel.hasAttribute("data-stock-catalog-busy")) {
        return blockSubmit(
          "Wait — items are still loading. Try again in a moment.",
          submitBtn || floatRoot
        );
      }
      if (!ready.length) {
        const firstQty =
          panel.querySelector("[data-stock-shop-cell] [data-stock-qty]:not([disabled])") ||
          panel.querySelector("[data-item-search]");
        return blockSubmit(
          "Add items first — enter quantity on at least one shop cell.",
          firstQty || panel
        );
      }
      if (mode === "request" && !requestingShopId) {
        return blockSubmit(
          "Choose sending shop first — click a shop column header.",
          document.querySelector("[data-stock-request-shop-header]") || requestingLabelEl
        );
      }
      if (
        mode === "request" &&
        !isTrade &&
        stockReq.request.note &&
        !(floatNote?.value || "").trim()
      ) {
        return blockSubmit(
          "Enter a transfer note first — in Transfer details (submit panel).",
          floatNote
        );
      }
      if (mode === "request" && isTradeIn && stockReq.in.supplier) {
        const personName = (personNameInput?.value || "").trim();
        if (!personName) {
          return blockSubmit(
            "Enter the other person's name first — in the submit panel.",
            personNameInput
          );
        }
        if (normalizePersonPhone(personPhoneInput?.value).length !== 9) {
          return blockSubmit(
            "Enter the other person's phone first — in the submit panel.",
            personPhoneInput
          );
        }
      }
      if (mode === "request" && isTradeIn && stockReq.in.buying_price) {
        const missingPrice = ready.find((item) => {
          const raw = (
            item.cell.querySelector("[data-stock-buying-price]")?.value || ""
          ).trim();
          return !(Number(raw) > 0);
        });
        if (missingPrice) {
          return blockSubmit(
            `Enter the unit trade value first — for ${missingPrice.name}.`,
            missingPrice.cell.querySelector("[data-stock-buying-price]") ||
              missingPrice.cell
          );
        }
      }
      const missingSerial = ready.find((item) => {
        if (item.cell.getAttribute("data-track-serial") !== "1") return false;
        return cellSerialCount(item.cell) < item.quantity;
      });
      if (missingSerial) {
        return blockSubmit(
          `Scan serial numbers first — for ${missingSerial.name} · ${missingSerial.shopName}.`,
          missingSerial.cell.querySelector("[data-stock-qty]") || missingSerial.cell
        );
      }
      if (mode === "in") {
        autoApplyDetailsToReady({ silent: true });
        if (stockReq.in.supplier) {
          const phone = normalizePhone(floatSupplierPhone?.value);
          const name = (floatSupplierName?.value || "").trim();
          if (!phone || phone.length !== 9) {
            return blockSubmit(
              "Enter supplier phone first — in Supplier details (submit panel).",
              floatSupplierPhone
            );
          }
          if (!name) {
            return blockSubmit(
              "Enter supplier name first — in Supplier details (submit panel).",
              floatSupplierName
            );
          }
        }
        if (stockReq.in.payment_status && !(floatPayment?.value || "").trim()) {
          return blockSubmit(
            "Select payment status first — in Supplier details (submit panel).",
            floatPayment
          );
        }
        const missingPrice = ready.find((item) => !cellHasPrice(item.cell));
        if (missingPrice) {
          return blockSubmit(
            `Enter unit buying price first — for ${missingPrice.name} · ${missingPrice.shopName}.`,
            missingPrice.cell.querySelector("[data-stock-buying-price]") ||
              missingPrice.cell
          );
        }
        const missingSupplier = ready.find((item) => !cellHasSupplier(item.cell));
        if (missingSupplier) {
          return blockSubmit(
            "Apply supplier details first — use Supplier details in the submit panel.",
            floatPayment || floatSupplierPhone
          );
        }
      }
      if (mode === "out") {
        autoApplyDetailsToReady({ silent: true });
        const reason = (floatReason?.value || "").trim().toLowerCase();
        const refund = (floatRefund?.value || "").trim();
        if (stockReq.out.reason && !reason) {
          return blockSubmit(
            "Choose stock-out reason first — in Stock-out details (submit panel).",
            floatReason
          );
        }
        if (reason === "custom" && !(floatCustomReason?.value || "").trim()) {
          return blockSubmit(
            "Enter a custom reason first — in Stock-out details (submit panel).",
            floatCustomReason
          );
        }
        if (stockReq.out.refund) {
          if (refund !== "yes" && refund !== "no") {
            return blockSubmit(
              "Choose refund option first — in Stock-out details (submit panel).",
              floatRefund
            );
          }
          if (refund === "yes") {
            const amount = Number(floatRefundAmount?.value);
            if (
              !Number.isFinite(amount) ||
              amount <= 0 ||
              Math.abs(amount - Math.round(amount * 100) / 100) >= 1e-9
            ) {
              return blockSubmit(
                "Enter refund amount first — amount greater than zero, up to 2 decimals.",
                floatRefundAmount
              );
            }
          }
        }
        const missingOut = ready.find((item) => !cellHasOutDetails(item.cell));
        if (missingOut) {
          return blockSubmit(
            "Complete stock-out details first — in Stock-out details (submit panel).",
            floatReason
          );
        }
      }
      if (mode === "in" && requiresLoginCode && !loginVerified) {
        return blockSubmit(
          "Enter staff ID first — 6-digit verification in the submit panel.",
          loginCodeInput
        );
      }
      return false;
    };

    const enableReadyFields = (ready) => {
      // Disable all matrix fields first so empty cells are not posted.
      cells().forEach((cell) => {
        cell.querySelectorAll("[data-stock-field], [data-stock-qty], [data-stock-buying-price]").forEach(
          (field) => {
            field.disabled = true;
          }
        );
      });
      ready.forEach((item) => {
        stampMeta(item.cell);
        item.cell
          .querySelectorAll("[data-stock-field], [data-stock-qty], [data-stock-buying-price]")
          .forEach((field) => {
            field.disabled = false;
          });
      });
    };

    const renderSummary = () => {
      autoApplyDetailsToReady({ silent: true });
      const ready = collectReady();
      const units = ready.reduce((sum, item) => sum + item.quantity, 0);
      const shopIds = new Set(ready.map((item) => item.shopId).filter(Boolean));
      if (shopLabelEl) {
        if (mode === "request") {
          shopLabelEl.textContent = isTrade
            ? (personNameInput?.value || "").trim() || "Person"
            : fromShopFixedName ||
              (shopIds.size === 0
                ? "Choose receiving shop"
                : shopIds.size === 1
                  ? ready.find((item) => item.shopId)?.shopName || "1 shop"
                  : `${shopIds.size} shops`);
        } else {
          const singleShopName = panel.dataset.stockCatalogShopName || "";
          shopLabelEl.textContent =
            shopIds.size === 0
              ? singleShopName || "All shops"
              : shopIds.size === 1
                ? ready.find((item) => item.shopId)?.shopName || "1 shop"
                : `${shopIds.size} shops`;
        }
      }
      if (emptyEl) emptyEl.hidden = ready.length > 0;
      if (linesEl) {
        linesEl.hidden = ready.length === 0;

        const unitsLabel = (units) =>
          `${moneyLabel(units)} unit${units === 1 ? "" : "s"}`;
        const multiShop = shopIds.size > 1;
        let grandUnits = 0;
        let grandAmount = 0;
        let anyPrice = false;
        let anyEstimated = false;

        linesEl.innerHTML = ready
          .map((item) => {
            const name = escapeConfirmText(item.name);
            const shop = escapeConfirmText(item.shopName);
            const typed = Number(item.price);
            const cost = Number(item.cost);
            const hasTyped = Number.isFinite(typed) && typed > 0;
            const hasEst = !hasTyped && Number.isFinite(cost) && cost > 0;
            const lineTotal = hasTyped
              ? typed * item.quantity
              : hasEst
                ? cost * item.quantity
                : 0;
            if (hasTyped) anyPrice = true;
            if (hasEst) anyEstimated = true;
            grandUnits += item.quantity;
            grandAmount += lineTotal;
            const calc =
              lineTotal > 0
                ? `${moneyLabel(item.quantity)} × ${moneyLabel(
                    hasTyped ? typed : cost
                  )}`
                : `×${moneyLabel(item.quantity)}`;
            const amount = `<span class="stock-float-line-calc">${calc}</span>${
              lineTotal > 0
                ? `<strong>${hasEst ? "≈ " : ""}KSh ${moneyLabel(
                    lineTotal
                  )}</strong>`
                : ""
            }`;
            return `<li data-float-jump data-item-id="${escapeConfirmText(
              item.id
            )}" data-shop-id="${escapeConfirmText(
              item.shopId
            )}" role="button" tabindex="0" title="Edit ${name}">
                <span class="stock-float-line-label">
                  <span class="stock-float-line-title">${name}</span>
                  ${
                    multiShop
                      ? `<span class="stock-float-line-meta">${
                          mode === "request" ? `From ${shop}` : shop
                        }</span>`
                      : ""
                  }
                </span>
                <span class="stock-float-line-amount">${amount}</span>
                <button type="button" data-stock-float-remove data-item-id="${escapeConfirmText(
                  item.id
                )}" data-shop-id="${escapeConfirmText(
                  item.shopId
                )}" aria-label="Clear ${name}${
                  multiShop ? ` at ${shop}` : ""
                }">×</button>
              </li>`;
          })
          .join("");

        if (totalEl && totalCaptionEl && totalValueEl) {
          totalEl.hidden = ready.length === 0;
          if (anyEstimated && grandAmount > 0) {
            totalCaptionEl.textContent = `${
              mode === "out" ? "Est. loss" : "Est. total"
            } · ${unitsLabel(grandUnits)}`;
            totalValueEl.textContent = `≈ KSh ${moneyLabel(grandAmount)}`;
          } else if (anyPrice && grandAmount > 0) {
            totalCaptionEl.textContent = `Total · ${unitsLabel(grandUnits)}`;
            totalValueEl.textContent = `KSh ${moneyLabel(grandAmount)}`;
          } else {
            totalCaptionEl.textContent = "Total";
            totalValueEl.textContent = unitsLabel(grandUnits);
          }
        }
      }
      const parked = document.querySelector("[data-stock-parked]");
      const held = parked
        ? [...parked.querySelectorAll("[data-stock-shop-cell]")].filter(
            (c) => cellQty(c) > 0
          ).length
        : 0;
      if (heldEl) heldEl.hidden = held === 0;
      if (heldCountEl) heldCountEl.textContent = String(held);
      if (clearBtn) clearBtn.hidden = ready.length === 0;
      if (submitBtn) {
        // Keep submit clickable whenever there are ready items so validation can
        // jump the user to the first incomplete field.
        submitBtn.disabled = catalogBusy || ready.length === 0;
      }
    };

    const clearCell = (cell) => {
      const qty = cell.querySelector("[data-stock-qty]");
      const price = cell.querySelector("[data-stock-buying-price]");
      const serials = cell.querySelector("[data-stock-serials]");
      if (qty) qty.value = "";
      if (price) price.value = "";
      if (serials) serials.value = "";
      markFilled(cell);
    };

    const clearAll = () => {
      cells().forEach(clearCell);
      setApplyStatus("");
      renderSummary();
    };

    const refreshIcons = () => {
      if (window.lucide?.createIcons) window.lucide.createIcons();
    };

    const modalSerials = () =>
      [...(serialModalScanned?.querySelectorAll("[data-stock-serial-scanned-value]") || [])]
        .filter((el) => el.closest("li")?.dataset.serialBlocked !== "1")
        .map((el) => String(el.textContent || "").trim().toUpperCase())
        .filter(Boolean);

    const syncModalCount = () => {
      const serials = modalSerials();
      if (serialModalCount) serialModalCount.textContent = String(serials.length);
      if (serialModalScanned) {
        serialModalScanned.hidden = serials.length === 0;
      }
    };

    const clearModalEntryState = () => {
      if (!serialModalEntry) return;
      serialModalEntry.classList.remove("is-duplicate");
      delete serialModalEntry.dataset.serialBlocked;
      const entryRow = serialModalEntry.closest(".stock-serial-row");
      if (entryRow) clearSerialInStockState(entryRow);
    };

    const focusModalEntry = () => {
      serialModalEntry?.focus({ preventScroll: true });
    };

    const createModalScannedItem = (serial) => {
      if (!serialModalScanned || !serial) return null;
      const li = document.createElement("li");
      li.className = "stock-serial-modal-scanned-item";
      li.dataset.serialValue = serial;

      const value = document.createElement("span");
      value.className = "stock-serial-modal-scanned-value";
      value.setAttribute("data-stock-serial-scanned-value", "");
      value.textContent = serial;
      li.appendChild(value);

      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "stock-serial-modal-scanned-remove";
      remove.setAttribute("data-stock-serial-scanned-remove", "");
      remove.setAttribute("aria-label", `Remove ${serial}`);
      remove.innerHTML = '<i data-lucide="x" aria-hidden="true"></i>';
      li.appendChild(remove);

      serialModalScanned.prepend(li);
      refreshIcons();
      syncModalCount();
      return li;
    };

    let modalCommitBusy = false;
    let lastModalCommitSerial = "";
    let lastModalCommitAt = 0;
    const MODAL_COMMIT_DEDUPE_MS = 1000;

    const dispatchModalCommitSettled = (detail = {}) => {
      serialModalEntry?.dispatchEvent(
        new CustomEvent("myshop:serial-commit-settled", { bubbles: true, detail })
      );
    };

    const commitModalEntry = async ({ serial: serialOverride } = {}) => {
      if (modalCommitBusy || !serialModalEntry) {
        dispatchModalCommitSettled({ ok: false, reason: "busy" });
        return false;
      }

      let serial = String(serialOverride || serialModalEntry.value || "")
        .trim()
        .toUpperCase();
      if (!serial) {
        dispatchModalCommitSettled({ ok: false, reason: "empty" });
        return false;
      }

      const now = Date.now();
      if (
        serial === lastModalCommitSerial &&
        now - lastModalCommitAt < MODAL_COMMIT_DEDUPE_MS
      ) {
        serialModalEntry.value = "";
        clearModalEntryState();
        focusModalEntry();
        dispatchModalCommitSettled({ ok: false, reason: "dedupe", serial });
        return false;
      }

      if (modalSerials().includes(serial)) {
        serialModalEntry.value = "";
        clearModalEntryState();
        serialModalEntry.classList.add("is-duplicate");
        window.setTimeout(() => serialModalEntry.classList.remove("is-duplicate"), 700);
        focusModalEntry();
        dispatchModalCommitSettled({ ok: false, reason: "duplicate", serial });
        return false;
      }

      if ((mode === "out" || mode === "request") && !isTradeIn) {
        const root = serialModalEntry.closest("[data-serial-search-root]");
        const firstOption = root?.querySelector(
          ".stock-supplier-suggest button:not([disabled])"
        );
        if (firstOption) {
          const picked = String(firstOption.textContent || "").trim().toUpperCase();
          if (picked) serial = picked;
        }
      }

      // Clear immediately so the next scan never appends to the same field.
      serialModalEntry.value = "";
      clearModalEntryState();

      modalCommitBusy = true;
      let ok = false;
      try {
        if (mode === "in" || isTradeIn) {
          serialModalEntry.value = serial;
          await runSerialInStockCheck(serialModalEntry, {
            itemId: activeSerialCell?.dataset.itemId || "",
            container: serialModalScanned,
            immediate: true,
          });
          serialModalEntry.value = "";
          if (
            serialModalEntry.dataset.serialBlocked === "1" ||
            serialModalEntry.closest(".stock-serial-row")?.classList.contains(
              "is-already-in-stock"
            )
          ) {
            focusModalEntry();
            return false;
          }
        }

        createModalScannedItem(serial);
        lastModalCommitSerial = serial;
        lastModalCommitAt = Date.now();
        ok = true;
        return true;
      } finally {
        modalCommitBusy = false;
        serialModalEntry.value = "";
        clearModalEntryState();
        focusModalEntry();
        dispatchModalCommitSettled({ ok, serial });
      }
    };

    const resetSerialModal = () => {
      if (serialModalScanned) serialModalScanned.innerHTML = "";
      if (serialModalEntry) {
        serialModalEntry.value = "";
        clearModalEntryState();
      }
      syncModalCount();
    };

    const openSerialModal = (cell) => {
      if (!serialModal) return;
      activeSerialCell = cell;
      const itemName = cell.dataset.itemName || "Item";
      const shopName = cell.dataset.shopName || "Shop";
      if (serialModalTitle) serialModalTitle.textContent = itemName;
      if (serialModalShop) serialModalShop.textContent = shopName;
      if (serialModalEntry) {
        // Trade-in brings serials that are not in stock yet — free entry.
        serialModalEntry.placeholder = isTradeIn
          ? "Enter serial number"
          : mode === "request"
            ? "Search serial to transfer"
            : serialModalEntry.placeholder;
      }
      resetSerialModal();
      lastModalCommitSerial = "";
      lastModalCommitAt = 0;
      const existing = String(cell.querySelector("[data-stock-serials]")?.value || "")
        .split(/[\n,]+/)
        .map((s) => s.trim().toUpperCase())
        .filter(Boolean);
      existing.forEach((s) => createModalScannedItem(s));
      syncModalCount();
      window.MyShopSerialScan?.enhance?.(serialModal);
      serialModal.hidden = false;
      serialModal.setAttribute("aria-hidden", "false");
      document.body.classList.add("workspace-modal-open");
      focusModalEntry();
    };

    const closeSerialModal = ({ save = false } = {}) => {
      const cell = activeSerialCell;
      if (save && cell) {
        const blocked = serialModalScanned?.querySelector(
          "li.is-already-in-stock, li[data-serial-blocked='1']"
        );
        if (blocked) {
          blocked.scrollIntoView({ behavior: "smooth", block: "nearest" });
          focusModalEntry();
          return;
        }
        const pending = String(serialModalEntry?.value || "").trim();
        if (pending) {
          commitModalEntry().then((ok) => {
            if (ok) closeSerialModal({ save: true });
          });
          return;
        }
        const serials = modalSerials();
        const unique = [...new Set(serials)];
        const serialHidden = cell.querySelector("[data-stock-serials]");
        const qtyInput = cell.querySelector("[data-stock-qty]");
        if (serialHidden) serialHidden.value = unique.join("\n");
        if (qtyInput) qtyInput.value = unique.length ? String(unique.length) : "";
        markFilled(cell);
        renderSummary();
      }
      activeSerialCell = null;
      if (serialModal) {
        serialModal.hidden = true;
        serialModal.setAttribute("aria-hidden", "true");
      }
      document.body.classList.remove("workspace-modal-open");
      if (!cell) return;
      markFilled(cell);
      const row = cell.closest("[data-item-row]");
      if (save && row && promoteCompletedRow(row)) {
        focusItemSearch();
        return;
      }
      if (save && (mode === "in" || isTradeIn)) {
        const price = cell.querySelector("[data-stock-buying-price]");
        if (price && !String(price.value || "").trim()) {
          price.focus();
          price.select?.();
        }
      }
    };

    const runSerialSearch = async (input) => {
      if (
        (mode !== "out" && mode !== "request") ||
        isTradeIn ||
        !serialSearchUrl ||
        !activeSerialCell
      )
        return;
      const itemId = activeSerialCell.dataset.itemId || "";
      const shopId = activeSerialCell.dataset.shopId || "";
      if (!itemId || !shopId) return;
      const root = input.closest("[data-serial-search-root]");
      const suggest = root?.querySelector("[data-serial-suggest]");
      if (!suggest) return;
      const query = String(input.value || "").trim().toUpperCase();
      const seq = ++serialSearchSeq;
      const params = new URLSearchParams({
        item_id: itemId,
        shop_id: shopId,
        q: query,
      });
      modalSerials().forEach((serial) => {
        if (serial !== query) params.append("exclude", serial);
      });
      try {
        const response = await fetch(`${serialSearchUrl}?${params.toString()}`, {
          headers: { Accept: "application/json" },
          credentials: "same-origin",
        });
        if (!response.ok) return;
        const data = await response.json();
        if (seq !== serialSearchSeq) return;
        const results = Array.isArray(data.results) ? data.results : [];
        suggest.innerHTML = "";
        if (!results.length) {
          suggest.hidden = true;
          return;
        }
        results.slice(0, 8).forEach((serial) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "stock-supplier-suggest-option";
          btn.textContent = serial;
          btn.addEventListener("mousedown", (event) => {
            event.preventDefault();
            input.value = serial;
            suggest.hidden = true;
            commitModalEntry({ serial });
          });
          suggest.appendChild(btn);
        });
        suggest.hidden = false;
      } catch (_err) {
        /* ignore */
      }
    };

    // Float collapse (mobile)
    const floatToggle = floatRoot?.querySelector("[data-stock-float-toggle]");
    const floatCollapseMq = window.matchMedia("(max-width: 1199px)");
    const floatCollapseKey = `stock-float-collapsed:${mode}`;
    const setFloatCollapsed = (collapsed, { persist = true } = {}) => {
      if (!floatRoot || !floatToggle) return;
      const next = Boolean(collapsed) && floatCollapseMq.matches;
      floatRoot.classList.toggle("is-collapsed", next);
      floatToggle.setAttribute("aria-expanded", next ? "false" : "true");
      if (persist) {
        try {
          sessionStorage.setItem(floatCollapseKey, next ? "1" : "0");
        } catch (_err) {
          /* ignore */
        }
      }
    };
    floatToggle?.addEventListener("click", () => {
      setFloatCollapsed(!floatRoot.classList.contains("is-collapsed"));
    });
    try {
      const storedCollapsed = sessionStorage.getItem(floatCollapseKey);
      setFloatCollapsed(
        storedCollapsed === null ? true : storedCollapsed === "1",
        { persist: false }
      );
    } catch (_err) {
      setFloatCollapsed(true, { persist: false });
    }

    if (floatRefund) {
      floatRefund.addEventListener("change", () => {
        const show = floatRefund.value === "yes";
        if (floatRefundAmountWrap) floatRefundAmountWrap.hidden = !show;
        if (!show && floatRefundAmount) floatRefundAmount.value = "";
        renderSummary();
      });
    }

    const syncFloatCustomReasonVisibility = () => {
      const show = (floatReason?.value || "").toLowerCase() === "custom";
      const wrap = floatRoot?.querySelector("[data-stock-float-custom-reason-wrap]");
      if (wrap) {
        wrap.hidden = !show;
        wrap.classList.toggle("is-custom-reason-visible", show);
      }
      if (!show && floatCustomReason) floatCustomReason.value = "";
    };
    if (floatReason) {
      floatReason.addEventListener("change", () => {
        syncFloatCustomReasonVisibility();
        renderSummary();
      });
      syncFloatCustomReasonVisibility();
    }

    panel.addEventListener("input", (event) => {
      const cell = event.target.closest?.("[data-stock-shop-cell]");
      if (!cell) return;
      if (
        event.target.matches("[data-stock-qty], [data-stock-buying-price]")
      ) {
        markFilled(cell);
        renderSummary();
      }
    });

    // Enter: qty → buying price (stock-in), then promote + jump to search for the next item.
    panel.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (
        !target.matches(
          "[data-stock-shop-cell] [data-stock-qty]:not([type='hidden']):not([readonly]), [data-stock-shop-cell] [data-stock-buying-price]"
        )
      ) {
        return;
      }
      const cell = target.closest("[data-stock-shop-cell]");
      const row = target.closest("[data-item-row]");
      if (!cell || !row) return;
      event.preventDefault();
      event.stopPropagation();
      markFilled(cell);
      renderSummary();

      if (target.matches("[data-stock-qty]")) {
        if (mode === "in") {
          const price = cell.querySelector("[data-stock-buying-price]");
          if (price && !String(price.value || "").trim()) {
            price.focus();
            price.select?.();
            return;
          }
        }
        if (promoteCompletedRow(row)) {
          focusItemSearch();
          return;
        }
        if (mode === "in") {
          const price = cell.querySelector("[data-stock-buying-price]");
          price?.focus();
          price?.select?.();
        }
        return;
      }

      if (target.matches("[data-stock-buying-price]")) {
        if (cellQty(cell) <= 0) {
          const qty = cell.querySelector(
            "[data-stock-qty]:not([type='hidden']):not([readonly])"
          );
          qty?.focus();
          qty?.select?.();
          setApplyStatus("Enter quantity before this item moves up.", true);
          return;
        }
        if (promoteCompletedRow(row)) {
          focusItemSearch();
          return;
        }
      }
    });

    // Promote/sink only after the user leaves the item row (moves to another item).
    panel.addEventListener("focusout", (event) => {
      const fromRow = event.target.closest?.("[data-item-row]");
      if (!fromRow) return;
      const toEl = event.relatedTarget;
      const toRow =
        toEl instanceof Element ? toEl.closest("[data-item-row]") : null;
      if (toRow === fromRow) return;
      // Ignore blur into the serial modal — user is still editing this cell.
      if (
        toEl instanceof Element &&
        serialModal &&
        !serialModal.hidden &&
        serialModal.contains(toEl)
      ) {
        return;
      }
      promoteRowAfterLeave(fromRow);
    });

    const serialCellFromEvent = (event) => {
      const openEl = event.target.closest?.("[data-stock-serial-open]");
      if (openEl) {
        const cell = openEl.closest("[data-stock-shop-cell]");
        if (cell && !cell.querySelector("[data-stock-qty]")?.disabled) return cell;
      }
      const qty = event.target.closest?.("[data-stock-qty]");
      const cell = qty?.closest?.("[data-stock-shop-cell]");
      if (
        cell &&
        cell.getAttribute("data-track-serial") === "1" &&
        !qty.disabled
      ) {
        return cell;
      }
      return null;
    };

    const ensureSerialQtyControl = (cell) => {
      if (!cell || cell.getAttribute("data-track-serial") !== "1") return;
      const qty = cell.querySelector("[data-stock-qty]");
      if (!qty) return;
      if (!qty.hasAttribute("data-stock-serial-open")) {
        qty.setAttribute("data-stock-serial-open", "");
      }
      if (!qty.hasAttribute("data-stock-serial-count")) {
        qty.setAttribute("data-stock-serial-count", "");
      }
      qty.classList.add("stock-list-input--serial");
      qty.readOnly = true;
      if (qty.type === "number") {
        // Convert leftover number inputs so qty can only come from serial pick.
        const next = document.createElement("input");
        next.type = "text";
        next.className = qty.className;
        next.name = qty.name || "quantity";
        next.value = qty.value || "";
        next.placeholder = qty.placeholder || "0";
        next.inputMode = "numeric";
        next.readOnly = true;
        next.disabled = qty.disabled;
        [...qty.attributes].forEach((attr) => {
          if (attr.name === "type" || attr.name === "min" || attr.name === "step") {
            return;
          }
          if (!next.hasAttribute(attr.name)) {
            next.setAttribute(attr.name, attr.value);
          }
        });
        next.setAttribute("data-stock-qty", "");
        next.setAttribute("data-stock-serial-open", "");
        next.setAttribute("data-stock-serial-count", "");
        next.classList.add("stock-list-input--serial");
        next.title = "Click to enter serial numbers";
        qty.replaceWith(next);
      } else {
        qty.title = qty.title || "Click to enter serial numbers";
      }
    };

    const openSerialFromEvent = (event) => {
      const cell = serialCellFromEvent(event);
      if (!cell) return false;
      event.preventDefault();
      ensureSerialQtyControl(cell);
      openSerialModal(cell);
      return true;
    };

    const enhanceSerialCells = () => {
      cells().forEach((cell) => ensureSerialQtyControl(cell));
    };
    enhanceSerialCells();
    document.addEventListener("stock-catalog:rendered", enhanceSerialCells);
    panel.addEventListener("stock-catalog:load", enhanceSerialCells);
    const catalogRoot = panel.querySelector("[data-stock-catalog-root]");
    if (catalogRoot && typeof MutationObserver !== "undefined") {
      let enhanceTimer = 0;
      const catalogObserver = new MutationObserver(() => {
        window.clearTimeout(enhanceTimer);
        enhanceTimer = window.setTimeout(enhanceSerialCells, 30);
      });
      catalogObserver.observe(catalogRoot, { childList: true, subtree: true });
    }

    panel.addEventListener("click", (event) => {
      openSerialFromEvent(event);
    });
    panel.addEventListener("focusin", (event) => {
      openSerialFromEvent(event);
    });
    panel.addEventListener("keydown", (event) => {
      const cell = serialCellFromEvent(event);
      if (!cell) return;
      if (event.key === "Enter" || event.key === " ") {
        openSerialFromEvent(event);
      } else if (event.key.length === 1 || event.key === "Backspace") {
        // Quantity is derived from serials — block direct edits.
        event.preventDefault();
        openSerialFromEvent(event);
      }
    });

    document
      .querySelector("[data-stock-parked]")
      ?.addEventListener("click", (event) => {
        openSerialFromEvent(event);
      });
    document
      .querySelector("[data-stock-parked]")
      ?.addEventListener("focusin", (event) => {
        openSerialFromEvent(event);
      });

    serialModal?.addEventListener("click", (event) => {
      if (event.target.closest("[data-stock-serial-modal-close]")) {
        event.preventDefault();
        closeSerialModal({ save: false });
        return;
      }
      if (event.target.closest("[data-stock-serial-modal-done]")) {
        event.preventDefault();
        closeSerialModal({ save: true });
        return;
      }
      const remove = event.target.closest("[data-stock-serial-scanned-remove]");
      if (remove) {
        event.preventDefault();
        remove.closest("li")?.remove();
        syncModalCount();
        focusModalEntry();
      }
    });

    serialModal?.addEventListener("input", (event) => {
      if (!event.target.matches("[data-stock-serial-modal-entry]")) return;
      const raw = String(event.target.value || "");
      if (/[\r\n]/.test(raw)) {
        event.target.value = raw.replace(/[\r\n]+/g, "").trim().toUpperCase();
        commitModalEntry();
        return;
      }
      event.target.value = raw.toUpperCase();
      event.target.classList.remove("is-duplicate");
      if (
        (mode === "out" || mode === "request") &&
        !isTradeIn &&
        event.target.matches("[data-serial-search]")
      ) {
        window.clearTimeout(serialSearchTimer);
        serialSearchTimer = window.setTimeout(
          () => runSerialSearch(event.target),
          220
        );
      }
      if (mode === "in" || isTradeIn) {
        queueSerialInStockCheck(event.target, {
          itemId: activeSerialCell?.dataset.itemId || "",
          container: serialModalScanned,
        });
      }
    });

    serialModal?.addEventListener("myshop:serial-applied", (event) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (!target.matches("[data-stock-serial-modal-entry]")) return;
      const serial = String(event.detail?.serial || target.value || "")
        .trim()
        .toUpperCase();
      commitModalEntry(serial ? { serial } : {});
    });

    serialModal?.addEventListener("focusout", (event) => {
      if (mode !== "in" && !isTradeIn) return;
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (!target.matches("[data-stock-serial-modal-entry]")) return;
      queueSerialInStockCheck(target, {
        itemId: activeSerialCell?.dataset.itemId || "",
        container: serialModalScanned,
        immediate: true,
      });
    });

    serialModal?.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeSerialModal({ save: false });
        return;
      }
      if (event.key !== "Enter") return;
      if (!event.target.matches("[data-stock-serial-modal-entry]")) return;
      event.preventDefault();
      commitModalEntry();
    });

    floatRoot?.addEventListener("click", (event) => {
      const groupBtn = event.target.closest("[data-stock-float-remove-group]");
      if (groupBtn) {
        event.preventDefault();
        const itemId = groupBtn.getAttribute("data-item-id");
        cells()
          .filter((c) => c.dataset.itemId === itemId)
          .forEach(clearCell);
        renderSummary();
        return;
      }
      const removeBtn = event.target.closest("[data-stock-float-remove]");
      if (removeBtn) {
        event.preventDefault();
        const itemId = removeBtn.getAttribute("data-item-id");
        const shopId = removeBtn.getAttribute("data-shop-id");
        const cell = cells().find(
          (c) => c.dataset.itemId === itemId && c.dataset.shopId === shopId
        );
        if (cell) clearCell(cell);
        renderSummary();
        return;
      }
      // Click a ready line to jump to its shop cell and edit it there.
      const jumpLi = event.target.closest("[data-float-jump]");
      if (!jumpLi || !linesEl?.contains(jumpLi)) return;
      event.preventDefault();
      const jumpCell = cells().find(
        (c) =>
          c.dataset.itemId === jumpLi.getAttribute("data-item-id") &&
          c.dataset.shopId === jumpLi.getAttribute("data-shop-id")
      );
      if (!jumpCell) return;
      flashStockTarget(jumpCell);
      revealAndFocus(
        jumpCell.querySelector(
          "[data-stock-qty]:not([readonly]):not([disabled])"
        ) ||
          jumpCell.querySelector("[data-stock-buying-price]") ||
          jumpCell.querySelector("[data-stock-qty]") ||
          jumpCell
      );
    });

    floatRoot?.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      const jumpLi = event.target.closest?.("[data-float-jump]");
      if (!jumpLi || !linesEl?.contains(jumpLi)) return;
      event.preventDefault();
      jumpLi.click();
    });

    clearBtn?.addEventListener("click", clearAll);

    applyBtn?.addEventListener("click", () => {
      if (mode === "request") return;
      const ready = collectReady();
      if (!ready.length) {
        setApplyStatus("Add quantity on at least one shop cell first.", true);
        return;
      }
      if (mode === "in" && stockReq.in.supplier && !supplierCoreReady()) {
        setApplyStatus("Enter supplier name and phone first.", true);
        return;
      }
      if (mode === "out" && !floatOutReady()) {
        const reason = (floatReason?.value || "").trim().toLowerCase();
        if (reason === "custom" && !(floatCustomReason?.value || "").trim()) {
          setApplyStatus("Enter a custom reason.", true);
        } else {
          setApplyStatus("Choose reason and refund details.", true);
        }
        return;
      }
      autoApplyDetailsToReady({ silent: false });
      renderSummary();
    });

    /* ── Supplier live search (submit panel + any in-form fields) ───────── */
    const supplierSearchUrl =
      form.dataset.supplierSearchUrl ||
      form.getAttribute("data-supplier-search-url") ||
      "";
    const floatPhoneWrap = floatRoot?.querySelector("[data-stock-float-phone-wrap]");
    const floatSupplierIso = floatRoot?.querySelector("[data-stock-float-supplier-iso]");
    let supplierSearchTimer = 0;
    let supplierSearchSeq = 0;
    let fillingSupplier = false;

    const setFloatCountry = (dial, iso) => {
      if (floatSupplierDial && dial) floatSupplierDial.value = dial;
      if (floatSupplierIso && iso) floatSupplierIso.value = iso;
      const dialDisplay = floatPhoneWrap?.querySelector("[data-stock-dial-display]");
      const flagImg = floatPhoneWrap?.querySelector("[data-stock-flag-img]");
      if (dialDisplay && dial) dialDisplay.textContent = dial;
      if (flagImg && iso) {
        flagImg.src = `/static/img/flags/${String(iso).toLowerCase()}.png`;
      }
      if (floatSupplierPhone?.value) {
        floatSupplierPhone.value = normalizePhone(floatSupplierPhone.value);
      }
    };

    const hideSupplierSuggest = (root) => {
      const nodes = root
        ? root.querySelectorAll("[data-supplier-suggest]")
        : form.querySelectorAll("[data-supplier-suggest]");
      nodes?.forEach((el) => {
        el.hidden = true;
        el.innerHTML = "";
      });
    };

    const resolveSupplierFields = (fromInput) => {
      const floatScope = fromInput?.closest?.("[data-stock-float-apply]");
      if (floatScope || fromInput?.matches?.("[data-stock-float-supplier-name], [data-stock-float-supplier-phone]")) {
        return {
          nameInput: floatSupplierName,
          phoneInput: floatSupplierPhone,
          dialRoot: floatPhoneWrap || floatRoot,
          idInput: floatSupplierId,
          scope: floatRoot || form,
        };
      }
      const cell = fromInput?.closest?.("[data-stock-shop-cell], [data-stock-item-inputs], .buy-stock-pick-inputs");
      if (cell) {
        return {
          nameInput: cell.querySelector("[data-stock-supplier-name], [data-stock-float-supplier-name]"),
          phoneInput: cell.querySelector("[data-stock-supplier-phone], [data-stock-float-supplier-phone]"),
          dialRoot: cell.querySelector("[data-stock-phone-field]") || cell,
          idInput: cell.querySelector("[data-stock-supplier-id], [data-stock-float-supplier-id]"),
          scope: cell,
        };
      }
      return {
        nameInput: floatSupplierName,
        phoneInput: floatSupplierPhone,
        dialRoot: floatPhoneWrap || floatRoot,
        idInput: floatSupplierId,
        scope: floatRoot || form,
      };
    };

    const applySupplierResult = (fromInput, supplier) => {
      if (!supplier) return;
      fillingSupplier = true;
      const targets = resolveSupplierFields(fromInput);
      if (targets.nameInput) {
        targets.nameInput.value = String(supplier.name || "").toUpperCase();
      }
      setFloatCountry(supplier.dial || "+254", supplier.iso || "KE");
      if (targets.dialRoot && targets.dialRoot !== floatPhoneWrap) {
        const dialInput =
          targets.dialRoot.querySelector?.(
            "[data-stock-supplier-dial], [data-stock-float-supplier-dial]"
          ) || null;
        const isoInput =
          targets.dialRoot.querySelector?.(
            "[data-stock-supplier-iso], [data-stock-float-supplier-iso]"
          ) || null;
        const dialDisplay = targets.dialRoot.querySelector?.("[data-stock-dial-display]");
        const flagImg = targets.dialRoot.querySelector?.("[data-stock-flag-img]");
        if (dialInput) dialInput.value = supplier.dial || "+254";
        if (isoInput) isoInput.value = supplier.iso || "KE";
        if (dialDisplay) dialDisplay.textContent = supplier.dial || "+254";
        if (flagImg && supplier.iso) {
          flagImg.src = `/static/img/flags/${String(supplier.iso).toLowerCase()}.png`;
        }
      }
      if (targets.phoneInput) {
        targets.phoneInput.value = normalizePhone(supplier.phone || "");
        targets.phoneInput.dataset.supplierResolved = "1";
      }
      // Keep float fields in sync when picking from a row/cell field.
      if (targets.nameInput !== floatSupplierName && floatSupplierName) {
        floatSupplierName.value = String(supplier.name || "").toUpperCase();
      }
      if (targets.phoneInput !== floatSupplierPhone && floatSupplierPhone) {
        floatSupplierPhone.value = normalizePhone(supplier.phone || "");
        floatSupplierPhone.dataset.supplierResolved = "1";
      }
      if (targets.idInput) {
        targets.idInput.value = supplier.id != null ? String(supplier.id) : "";
      }
      if (floatSupplierId && targets.idInput !== floatSupplierId) {
        floatSupplierId.value = supplier.id != null ? String(supplier.id) : "";
      }
      fillingSupplier = false;
      hideSupplierSuggest(targets.scope);
      hideSupplierSuggest(floatRoot);
      autoApplyDetailsToReady({ silent: false });
      renderSummary();
    };

    const renderSupplierSuggest = (input, results) => {
      const root = input.closest("[data-supplier-search-root]");
      const suggest = root?.querySelector("[data-supplier-suggest]");
      if (!suggest) return;
      suggest.innerHTML = "";
      if (!results.length) {
        suggest.hidden = true;
        return;
      }
      const by = input.getAttribute("data-supplier-search") || "name";
      results.forEach((supplier) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "stock-supplier-suggest-option";
        btn.innerHTML = "<strong></strong><small></small>";
        const phoneLabel = `${supplier.dial || ""}${supplier.phone || ""}`;
        if (by === "name") {
          btn.querySelector("strong").textContent = supplier.name || "";
          btn.querySelector("small").textContent = phoneLabel;
        } else {
          btn.querySelector("strong").textContent = phoneLabel;
          btn.querySelector("small").textContent = supplier.name || "";
        }
        btn.addEventListener("mousedown", (event) => {
          event.preventDefault();
          applySupplierResult(input, supplier);
        });
        suggest.appendChild(btn);
      });
      suggest.hidden = false;
    };

    const runSupplierSearch = async (input) => {
      if (!supplierSearchUrl || fillingSupplier || mode !== "in") return;
      const by = input.getAttribute("data-supplier-search");
      if (!by) return;
      const query = (input.value || "").trim();
      const root = input.closest("[data-supplier-search-root]");
      const minLen = by === "phone" ? 2 : 2;
      if (query.length < minLen) {
        hideSupplierSuggest(root);
        return;
      }

      const dial =
        (floatSupplierDial?.value || "").trim() ||
        (
          input
            .closest("[data-stock-phone-field]")
            ?.querySelector(
              "[data-stock-float-supplier-dial], [data-stock-supplier-dial]"
            )?.value || ""
        ).trim();
      const seq = ++supplierSearchSeq;
      const params = new URLSearchParams({ q: query, by });
      if (by === "phone" && dial) params.set("dial", dial);

      try {
        const response = await fetch(`${supplierSearchUrl}?${params.toString()}`, {
          headers: { Accept: "application/json" },
          credentials: "same-origin",
        });
        if (!response.ok) return;
        const data = await response.json();
        if (seq !== supplierSearchSeq) return;
        const results = Array.isArray(data.results) ? data.results : [];
        renderSupplierSuggest(input, results);

        // Phone → autofill name. Name → suggest only; user must pick a row.
        if (by !== "phone") return;
        const digits = (value) => String(value || "").replace(/\D+/g, "");
        const qDigits = digits(query);
        if (qDigits.length < 7 || !results.length) return;
        const match =
          results.find((row) => digits(row.phone) === qDigits) ||
          (results.length === 1 &&
          digits(results[0].phone).includes(qDigits)
            ? results[0]
            : null);
        if (match) applySupplierResult(input, match);
      } catch (_error) {
        /* ignore network errors while typing */
      }
    };

    const queueSupplierSearch = (input) => {
      window.clearTimeout(supplierSearchTimer);
      supplierSearchTimer = window.setTimeout(() => runSupplierSearch(input), 200);
    };

    const onSupplierFieldInput = (target) => {
      if (!(target instanceof Element)) return;
      if (!target.matches("[data-supplier-search]")) return;
      if (target.matches("[data-stock-float-supplier-name], [data-stock-supplier-name]")) {
        const start = target.selectionStart;
        const end = target.selectionEnd;
        target.value = String(target.value || "").toUpperCase();
        if (typeof start === "number" && typeof end === "number") {
          target.setSelectionRange(start, end);
        }
      } else if (
        target.matches("[data-stock-float-supplier-phone], [data-stock-supplier-phone]")
      ) {
        delete target.dataset.supplierResolved;
        target.value = normalizePhone(target.value);
      }
      if (floatSupplierId) floatSupplierId.value = "";
      const idInScope = resolveSupplierFields(target).idInput;
      if (idInScope) idInScope.value = "";
      queueSupplierSearch(target);
      renderSummary();
    };

    form.addEventListener("input", (event) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (target.matches("[data-supplier-search]")) {
        onSupplierFieldInput(target);
        return;
      }
      if (
        target.matches(
          "[data-stock-float-payment], [data-stock-float-reason], [data-stock-float-custom-reason], [data-stock-float-refund], [data-stock-float-refund-amount]"
        )
      ) {
        if (target.matches("[data-stock-float-refund]")) {
          const show = target.value === "yes";
          if (floatRefundAmountWrap) floatRefundAmountWrap.hidden = !show;
          if (!show && floatRefundAmount) floatRefundAmount.value = "";
        }
        if (target.matches("[data-stock-float-reason]")) {
          syncFloatCustomReasonVisibility();
        }
        autoApplyDetailsToReady({ silent: true });
        renderSummary();
      }
    });
    form.addEventListener("change", (event) => {
      const target = event.target;
      if (
        target instanceof Element &&
        target.matches(
          "[data-stock-float-payment], [data-stock-float-reason], [data-stock-float-custom-reason], [data-stock-float-refund], [data-stock-float-refund-amount]"
        )
      ) {
        if (target.matches("[data-stock-float-reason]")) {
          syncFloatCustomReasonVisibility();
        }
        autoApplyDetailsToReady({ silent: false });
      }
      renderSummary();
    });
    form.addEventListener("focusin", (event) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (!target.matches("[data-supplier-search]")) return;
      if ((target.value || "").trim().length >= 2) queueSupplierSearch(target);
    });
    form.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (!target.matches("[data-supplier-search]")) return;
      const root = target.closest("[data-supplier-search-root]");
      const first = root?.querySelector(
        ".stock-supplier-suggest-option:not([disabled])"
      );
      if (!first) return;
      event.preventDefault();
      first.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
    });

    document.addEventListener("mousedown", (event) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (target.closest("[data-supplier-search-root]")) return;
      hideSupplierSuggest(form);
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") hideSupplierSuggest(form);
    });

    const countryMenu = document.querySelector("[data-stock-country-menu]");
    const countrySearch = countryMenu?.querySelector("[data-stock-country-search]");
    const countryOptions = [
      ...(countryMenu?.querySelectorAll(".stock-country-option") || []),
    ];
    let activePhoneField = null;

    const closeCountryMenu = () => {
      if (!countryMenu) return;
      countryMenu.hidden = true;
      floatRoot
        ?.querySelectorAll("[data-stock-country-trigger][aria-expanded='true']")
        .forEach((btn) => btn.setAttribute("aria-expanded", "false"));
      activePhoneField = null;
      if (countrySearch) countrySearch.value = "";
      countryOptions.forEach((option) => {
        if (option.parentElement) option.parentElement.hidden = false;
      });
    };

    const openCountryMenu = (trigger) => {
      if (!countryMenu || !trigger || trigger.disabled) return;
      const phoneField = trigger.closest("[data-stock-phone-field]");
      if (!phoneField) return;
      activePhoneField = phoneField;
      const rect = trigger.getBoundingClientRect();
      const menuWidth = Math.min(264, window.innerWidth - 24);
      let left = rect.left;
      if (left + menuWidth > window.innerWidth - 12) {
        left = Math.max(12, window.innerWidth - menuWidth - 12);
      }
      let top = rect.bottom + 6;
      countryMenu.hidden = false;
      const menuHeight = countryMenu.offsetHeight || 240;
      if (top + menuHeight > window.innerHeight - 12) {
        top = Math.max(12, rect.top - menuHeight - 6);
      }
      countryMenu.style.left = `${left}px`;
      countryMenu.style.top = `${top}px`;
      trigger.setAttribute("aria-expanded", "true");
      const currentDial = floatSupplierDial?.value || "";
      countryOptions.forEach((option) => {
        option.classList.toggle("is-selected", option.dataset.dial === currentDial);
      });
      countrySearch?.focus();
    };

    floatRoot?.addEventListener("click", (event) => {
      const trigger = event.target.closest("[data-stock-country-trigger]");
      if (trigger && floatRoot.contains(trigger)) {
        event.preventDefault();
        if (trigger.getAttribute("aria-expanded") === "true") closeCountryMenu();
        else openCountryMenu(trigger);
      }
    });

    document.addEventListener("click", (event) => {
      const option = event.target.closest?.(".stock-country-option");
      if (option && countryMenu && !countryMenu.hidden && countryMenu.contains(option)) {
        event.preventDefault();
        const { dial, iso } = option.dataset;
        if (dial && iso) {
          setFloatCountry(dial, iso);
          autoApplyDetailsToReady({ silent: true });
        }
        closeCountryMenu();
        renderSummary();
        return;
      }
      if (
        countryMenu &&
        !countryMenu.hidden &&
        !countryMenu.contains(event.target) &&
        !event.target.closest?.("[data-stock-country-trigger]")
      ) {
        closeCountryMenu();
      }
    });

    countrySearch?.addEventListener("input", () => {
      const q = countrySearch.value.trim().toLowerCase();
      countryOptions.forEach((option) => {
        const hay = `${option.dataset.name} ${option.dataset.dial} ${option.dataset.iso}`.toLowerCase();
        if (option.parentElement) {
          option.parentElement.hidden = Boolean(q) && !hay.includes(q);
        }
      });
    });

    panel.addEventListener("click", (event) => {
      if (mode !== "request") return;
      const header = event.target.closest("[data-stock-request-shop-header]");
      if (!header || !panel.contains(header)) return;
      event.preventDefault();
      setRequestingShop(header.dataset.shopId, header.dataset.shopName);
    });

    panel.addEventListener("keydown", (event) => {
      if (mode !== "request") return;
      if (event.key !== "Enter" && event.key !== " ") return;
      const header = event.target.closest("[data-stock-request-shop-header]");
      if (!header || !panel.contains(header)) return;
      event.preventDefault();
      setRequestingShop(header.dataset.shopId, header.dataset.shopName);
    });

    const restoreMatrixFields = () => {
      cells().forEach((cell) => {
        const isDestination =
          mode === "request" &&
          requestingShopId &&
          cell.dataset.shopId !== requestingShopId;
        const isSending =
          mode === "request" &&
          requestingShopId &&
          cell.dataset.shopId === requestingShopId;
        cell.classList.toggle("is-requesting-shop", Boolean(isSending));
        cell.classList.toggle("is-receiving-shop", Boolean(isDestination));
        cell
          .querySelectorAll("[data-stock-qty], [data-stock-buying-price]")
          .forEach((field) => {
            field.disabled = Boolean(isDestination);
          });
        // Keep hidden line meta enabled only when the cell still has qty.
        const filled = cellQty(cell) > 0 && !isDestination;
        cell.querySelectorAll("[data-stock-field]").forEach((field) => {
          field.disabled = !filled;
        });
      });
    };

    let submitInFlight = false;

    const matrixLoginCodeInput = floatRoot?.querySelector("[data-stock-float-login-code]");
    const matrixVerifyLoginUrl = form.getAttribute("data-verify-login-url") || "";

    loginCodeInput?.addEventListener("input", () => {
      loginVerified = false;
      window.clearTimeout(loginVerifyTimer);
      loginVerifyTimer = window.setTimeout(() => {
        verifyLoginCode();
      }, 220);
    });
    loginCodeInput?.addEventListener("blur", () => {
      verifyLoginCode();
    });

    form.addEventListener("submit", async (event) => {
      // Shelf panel buttons post natively as shelf_action — not a bulk submit.
      if (event.submitter && event.submitter.name === "shelf_action") return;
      event.preventDefault();
      if (submitInFlight) return;
      const ready = collectReady();
      if (focusFirstIncomplete(ready)) return;
      if (requiresLoginCode && !loginVerified) {
        const ok = await verifyLoginCode();
        if (!ok) {
          blockSubmit(
            "Enter staff ID first — 6-digit verification below.",
            loginCodeInput
          );
          return;
        }
      }
      if (!(await confirmHighUnitBuyingPrices(ready))) return;
      if (mode === "request") {
        if (requestingShopInput) requestingShopInput.value = requestingShopId;
        const noteValue = (floatNote?.value || "").trim();
        const personName = isTrade
          ? (personNameInput?.value || "").trim().toUpperCase()
          : "";
        const personPhone = isTrade
          ? normalizePersonPhone(personPhoneInput?.value)
          : "";
        ready.forEach((item) => {
          const noteField = item.cell.querySelector("[data-stock-note]");
          if (noteField) noteField.value = noteValue;
          if (isTrade) {
            const nameField = item.cell.querySelector(
              "[data-stock-supplier-name]"
            );
            const dialField = item.cell.querySelector(
              "[data-stock-supplier-dial]"
            );
            const phoneField = item.cell.querySelector(
              "[data-stock-supplier-phone]"
            );
            if (nameField) nameField.value = personName;
            if (dialField) dialField.value = "+254";
            if (phoneField) phoneField.value = personPhone;
          }
        });
      }

      if (mode === "in" && matrixLoginCodeInput && matrixVerifyLoginUrl) {
        const code = (matrixLoginCodeInput.value || "").trim();
        if (/^\d{6}$/.test(code)) {
          try {
            const { response, data } = await postWithCsrfRetry(matrixVerifyLoginUrl, {
              method: "POST",
              headers: { Accept: "application/json" },
              body: new URLSearchParams({ login_code: code }),
            });
            if (!response.ok || !data.ok) {
              setApplyStatus(data.error || "Enter a valid active staff 6-digit ID.", true);
              return;
            }
            if (data.allocated_to_shop === false) {
              const confirmed = await ensureStaffShopAllocationConfirmed({
                staffName: data.name || "",
                shopName:
                  data.shop_name || panel.dataset.stockCatalogShopName || "this shop",
                allocatedShopNames: Array.isArray(data.allocated_shop_names)
                  ? data.allocated_shop_names.filter(Boolean)
                  : [],
                action: "buy",
              });
              if (!confirmed) {
                setApplyStatus("Purchase cancelled — staff member is not allocated to this shop.");
                return;
              }
            }
          } catch (_error) {
            setApplyStatus("Could not verify staff allocation. Try again.", true);
            return;
          }
        }
      }

      submitInFlight = true;
      if (submitBtn) submitBtn.disabled = true;
      const pendingLabel =
        mode === "in"
          ? "Submitting stock in…"
          : mode === "out"
            ? "Submitting stock out…"
            : isTrade
              ? "Recording trade…"
              : "Submitting request…";
      setApplyStatus(pendingLabel);
      enableReadyFields(ready);

      try {
        const body = new FormData(form);
        body.set("ajax", "1");
        if (highUnitBuyingLines(ready).length) {
          body.set("confirm_high_buying_price", "1");
        }
        const { response, data } = await postWithCsrfRetry(
          form.getAttribute("action") || window.location.href,
          {
            method: "POST",
            headers: {
              Accept: "application/json",
              "X-Requested-With": "XMLHttpRequest",
            },
            body,
          }
        );
        if (!response.ok || !data.ok) {
          const errors = Array.isArray(data.errors) ? data.errors.filter(Boolean) : [];
          const error =
            data.error ||
            errors[0] ||
            "Could not submit. Your entries were kept — fix the issue and try again.";
          setApplyStatus(error, true);
          restoreMatrixFields();
          submitInFlight = false;
          renderSummary();
          return;
        }
        setApplyStatus(data.message || "Submitted successfully.");
        if (data.receipt_text && window.RichcomPrinter?.printReceipt) {
          try {
            await window.RichcomPrinter.printReceipt({
              text: data.receipt_text,
              channel: data.print_via || "",
              qr: data.receipt_qr || null,
              fontStyle: data.receipt_font || null,
              ticket: data.receipt_ticket || null,
              paperWidth: data.receipt_paper_width || "",
            });
          } catch (_printErr) {
            /* printing is best-effort; the movement already saved */
          }
        }
        import("./offline/catalog-cache.js")
          .then((mod) =>
            mod.notifyCatalogChanged?.({
              scopes: ["all"],
              reason: "stock_submit",
              softReload: true,
            })
          )
          .catch(() => {})
          .finally(() => {
            window.location.assign(data.next || window.location.href);
          });
        return;
      } catch (_error) {
        setApplyStatus(
          "Network error. Your entries were kept — try again.",
          true
        );
        restoreMatrixFields();
        submitInFlight = false;
        renderSummary();
      }
    });

    document.addEventListener("stock-catalog:rendered", () => {
      syncRequestingColumn();
      cells().forEach(markFilled);
      renderSummary();
    });
    document.addEventListener("stock-catalog:busy", (event) => {
      catalogBusy = Boolean(event.detail?.busy);
      renderSummary();
    });

    syncRequestingColumn();
    renderSummary();
    return;
  }
  /* ── End multi-shop matrix ───────────────────────────────────────────── */

  const floatRoot =
    form.querySelector("[data-stock-float]") ||
    document.querySelector("[data-stock-float]");
  const emptyEl = floatRoot?.querySelector("[data-stock-float-empty]");
  const heldEl = floatRoot?.querySelector("[data-stock-float-held]");
  const heldCountEl = floatRoot?.querySelector("[data-stock-float-held-count]");
  const summaryEl = floatRoot?.querySelector("[data-stock-float-summary]");
  const linesEl = floatRoot?.querySelector("[data-stock-float-lines]");
  const clearBtn =
    form.querySelector("[data-stock-float-clear]") ||
    floatRoot?.querySelector("[data-stock-float-clear]");
  const submitBtn = floatRoot?.querySelector("[data-stock-float-submit]");
  const submitLabelEl = submitBtn?.querySelector("[data-stock-submit-label]");
  const cartCountEl = form.querySelector("[data-buy-stock-count]");
  const readyCountEl = floatRoot?.querySelector("[data-stock-ready-count]");
  const readyUnitsEl = floatRoot?.querySelector("[data-stock-ready-units]");
  const usesCatalogApi = panel.hasAttribute("data-stock-catalog-api");
  let catalogBusy = usesCatalogApi && panel.hasAttribute("data-stock-catalog-busy");
  const simpleCatalog = panel.hasAttribute("data-stock-catalog-simple");
  const applyPanel = floatRoot?.querySelector("[data-stock-float-apply]");
  const applyBtn = floatRoot?.querySelector("[data-stock-float-apply-btn]");
  const applyStatus = floatRoot?.querySelector("[data-stock-float-apply-status]");
  const floatSupplierName = floatRoot?.querySelector("[data-stock-float-supplier-name]");
  const floatSupplierDial = floatRoot?.querySelector("[data-stock-float-supplier-dial]");
  const floatSupplierPhone = floatRoot?.querySelector("[data-stock-float-supplier-phone]");
  const floatSupplierId = floatRoot?.querySelector("[data-stock-float-supplier-id]");
  const floatPayment = floatRoot?.querySelector("[data-stock-float-payment]");
  const floatReason = floatRoot?.querySelector("[data-stock-float-reason]");
  const floatCustomReason = floatRoot?.querySelector("[data-stock-float-custom-reason]");
  const floatRefund = floatRoot?.querySelector("[data-stock-float-refund]");
  const floatRefundAmount = floatRoot?.querySelector("[data-stock-float-refund-amount]");
  const floatRefundAmountWrap = floatRoot?.querySelector("[data-stock-float-refund-amount-wrap]");
  const floatNote = floatRoot?.querySelector("[data-stock-float-note]");
  markOptionalLabel(floatSupplierPhone, stockReq.in.supplier);
  markOptionalLabel(floatSupplierName, stockReq.in.supplier);
  markOptionalLabel(floatPayment, stockReq.in.payment_status);
  markOptionalLabel(floatReason, stockReq.out.reason);
  markOptionalLabel(floatRefund, stockReq.out.refund);
  const loginCodeInput = floatRoot?.querySelector("[data-stock-float-login-code]");
  const loginStatusEl = floatRoot?.querySelector("[data-stock-float-login-status]");
  const verifyLoginUrl = form.getAttribute("data-verify-login-url") || "";
  const requiresLoginCode = Boolean(loginCodeInput);

  const getRows = () => [
    ...panel.querySelectorAll("[data-item-row][data-item-id]"),
    ...(document.querySelector("[data-stock-parked]")?.querySelectorAll("[data-item-row][data-item-id]") || []),
  ];
  // Deduplicate (parked rows are also under panel if nested).
  const rows = () => {
    const seen = new Set();
    return getRows().filter((row) => {
      const id = row.getAttribute("data-item-id");
      if (!id || seen.has(id)) return false;
      seen.add(id);
      return true;
    });
  };
  let appliedDetails = null;
  let loginVerified = false;
  let staffAllocatedToShop = null;
  let staffName = "";
  let staffAllocatedShopNames = [];
  let activeShopName = panel.dataset.stockCatalogShopName || "";
  let loginVerifyTimer = null;
  let loginVerifySeq = 0;
  let autoStockInFlight = false;
  let autoStockInTimer = null;

  const getInputsRow = (row) => {
    if (!row) return null;
    if (typeof panel.ensurePickInputs === "function") {
      panel.ensurePickInputs(row);
    }
    const nested = row.querySelector(":scope > [data-stock-item-inputs]");
    if (nested) return nested;
    const next = row.nextElementSibling;
    return next?.matches?.("[data-stock-item-inputs]") ? next : null;
  };

  const findItemRowFromNode = (node) => {
    const inputsRow = node?.closest?.("[data-stock-item-inputs]");
    if (!inputsRow) return null;
    const parentRow = inputsRow.closest("[data-item-row][data-item-id]");
    if (parentRow) return parentRow;
    const prev = inputsRow.previousElementSibling;
    return prev?.matches?.("[data-item-row][data-item-id]") ? prev : null;
  };

  const refreshIcons = () => {
    if (window.lucide?.createIcons) window.lucide.createIcons();
  };

  const floatToggle = floatRoot?.querySelector("[data-stock-float-toggle]");
  const floatCollapseMq = window.matchMedia("(max-width: 1199px)");
  const floatCollapseKey = `stock-float-collapsed:${mode}`;

  const setFloatCollapsed = (collapsed, { persist = true } = {}) => {
    if (!floatRoot || !floatToggle) return;
    const next = Boolean(collapsed) && floatCollapseMq.matches;
    floatRoot.classList.toggle("is-collapsed", next);
    floatToggle.setAttribute("aria-expanded", next ? "false" : "true");
    floatToggle.setAttribute(
      "aria-label",
      next ? "Open submit section" : "Close submit section"
    );
    if (persist && floatCollapseMq.matches) {
      try {
        sessionStorage.setItem(floatCollapseKey, next ? "1" : "0");
      } catch (_) {
        /* ignore */
      }
    }
  };

  const readStoredFloatCollapsed = () => {
    try {
      const stored = sessionStorage.getItem(floatCollapseKey);
      if (stored === "0") return false;
      if (stored === "1") return true;
    } catch (_) {
      /* ignore */
    }
    return true;
  };

  if (floatRoot && floatToggle) {
    setFloatCollapsed(readStoredFloatCollapsed(), { persist: false });
    floatToggle.addEventListener("click", () => {
      if (!floatCollapseMq.matches) return;
      setFloatCollapsed(!floatRoot.classList.contains("is-collapsed"));
    });
    const syncFloatCollapseForViewport = () => {
      if (!floatCollapseMq.matches) {
        floatRoot.classList.remove("is-collapsed");
        floatToggle.setAttribute("aria-expanded", "true");
        floatToggle.removeAttribute("aria-label");
        return;
      }
      setFloatCollapsed(readStoredFloatCollapsed(), { persist: false });
    };
    if (typeof floatCollapseMq.addEventListener === "function") {
      floatCollapseMq.addEventListener("change", syncFloatCollapseForViewport);
    } else if (typeof floatCollapseMq.addListener === "function") {
      floatCollapseMq.addListener(syncFloatCollapseForViewport);
    }
  }

  const tracksSerial = (row) =>
    mode !== "request" && row.dataset.trackSerial === "1";

  const getInlineSerialBag = (row) => getInputsRow(row);

  const getInlineSerialEntry = (row) =>
    getInlineSerialBag(row)?.querySelector("[data-stock-serial-entry]");

  const getInlineSerialScanned = (row) =>
    getInlineSerialBag(row)?.querySelector("[data-stock-serial-scanned]");

  const usesInlineSerialScanned = (row) => Boolean(getInlineSerialScanned(row));

  const getSerialRows = (row) => {
    if (usesInlineSerialScanned(row)) return [];
    return [...(getInlineSerialBag(row)?.querySelectorAll(".stock-serial-row") || [])];
  };

  const normalizeSerial = (value) => String(value || "").trim().toUpperCase();

  const collectSerials = (row) => {
    const scanned = getInlineSerialScanned(row);
    if (scanned) {
      return [
        ...new Set(
          [...scanned.querySelectorAll("[data-stock-serial-scanned-value]")]
            .map((el) => normalizeSerial(el.textContent))
            .filter(Boolean)
        ),
      ];
    }
    const seen = new Set();
    const serials = [];
    getSerialRows(row).forEach((serialRow) => {
      if (serialRow.dataset.serialBlocked === "1") return;
      const serial = normalizeSerial(
        serialRow.querySelector("[data-stock-serial-input]")?.value
      );
      if (!serial || seen.has(serial)) return;
      seen.add(serial);
      serials.push(serial);
    });
    return serials;
  };

  const inlineCommitState = new WeakMap();

  const getInlineCommitState = (row) =>
    inlineCommitState.get(row) || { busy: false, lastSerial: "", lastAt: 0 };

  const dispatchInlineCommitSettled = (entry, detail = {}) => {
    entry?.dispatchEvent(
      new CustomEvent("myshop:serial-commit-settled", { bubbles: true, detail })
    );
  };

  const createInlineScannedItem = (row, serial) => {
    const scanned = getInlineSerialScanned(row);
    if (!scanned || !serial) return null;
    const li = document.createElement("li");
    li.className = "stock-serial-scanned-item";
    li.dataset.serialValue = serial;

    const mark = document.createElement("span");
    mark.className = "stock-serial-scanned-mark";
    mark.setAttribute("aria-hidden", "true");
    mark.innerHTML = '<i data-lucide="check"></i>';
    li.appendChild(mark);

    const value = document.createElement("span");
    value.className = "stock-serial-scanned-value";
    value.setAttribute("data-stock-serial-scanned-value", "");
    value.textContent = serial;
    li.appendChild(value);

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "stock-serial-scanned-remove";
    remove.setAttribute("data-stock-serial-scanned-remove", "");
    remove.setAttribute("aria-label", `Remove ${serial}`);
    remove.innerHTML = '<i data-lucide="x" aria-hidden="true"></i>';
    li.appendChild(remove);

    scanned.prepend(li);
    if (scanned.hidden) scanned.hidden = false;
    refreshIcons();
    return li;
  };

  const commitInlineSerialEntry = async (row, { serial: serialOverride } = {}) => {
    const entry = getInlineSerialEntry(row);
    const scanned = getInlineSerialScanned(row);
    if (!entry || !scanned) return false;

    const state = getInlineCommitState(row);
    if (state.busy) {
      dispatchInlineCommitSettled(entry, { ok: false, reason: "busy" });
      return false;
    }

    let serial = normalizeSerial(serialOverride || entry.value);
    if (!serial) {
      dispatchInlineCommitSettled(entry, { ok: false, reason: "empty" });
      return false;
    }

    const now = Date.now();
    if (serial === state.lastSerial && now - state.lastAt < 1000) {
      entry.value = "";
      entry.focus?.();
      dispatchInlineCommitSettled(entry, { ok: false, reason: "dedupe", serial });
      return false;
    }

    if (collectSerials(row).includes(serial)) {
      entry.value = "";
      entry.classList.add("is-duplicate");
      window.setTimeout(() => entry.classList.remove("is-duplicate"), 700);
      entry.focus?.();
      dispatchInlineCommitSettled(entry, { ok: false, reason: "duplicate", serial });
      return false;
    }

    if (mode === "out") {
      const root = entry.closest("[data-serial-search-root]");
      const firstOption = root?.querySelector(
        ".stock-supplier-suggest-option:not([disabled])"
      );
      if (firstOption) {
        const picked = normalizeSerial(firstOption.textContent);
        if (picked) serial = picked;
      }
    }

    entry.value = "";
    entry.classList.remove("is-duplicate");
    delete entry.dataset.serialBlocked;

    state.busy = true;
    inlineCommitState.set(row, state);
    let ok = false;
    try {
      if (mode === "in") {
        entry.value = serial;
        await runSerialInStockCheck(entry, {
          itemId: row.dataset.itemId || "",
          container: scanned,
          immediate: true,
        });
        entry.value = "";
        if (
          entry.dataset.serialBlocked === "1" ||
          getSerialCheckHost(entry)?.classList.contains("is-already-in-stock")
        ) {
          entry.focus?.();
          return false;
        }
      }

      createInlineScannedItem(row, serial);
      state.lastSerial = serial;
      state.lastAt = Date.now();
      ok = true;
      refreshRowState(row);
      return true;
    } finally {
      state.busy = false;
      inlineCommitState.set(row, state);
      entry.value = "";
      entry.focus?.();
      dispatchInlineCommitSettled(entry, { ok, serial });
    }
  };

  const updateSerialRemoveButtons = (row) => {
    if (usesInlineSerialScanned(row)) return;
    const serialRows = getSerialRows(row);
    serialRows.forEach((serialRow) => {
      const removeBtn = serialRow.querySelector("[data-stock-serial-remove]");
      if (!removeBtn) return;
      removeBtn.hidden = serialRows.length <= 1;
    });
  };

  const phoneDigits = (value) => String(value || "").replace(/\D+/g, "");

  const normalizeNationalPhone = (raw, dial = "+254") => {
    let digits = phoneDigits(raw);
    const dialDigitsOnly = phoneDigits(dial);
    if (dialDigitsOnly && digits.startsWith(dialDigitsOnly) && digits.length > dialDigitsOnly.length) {
      digits = digits.slice(dialDigitsOnly.length);
    }
    while (digits.startsWith("0")) digits = digits.slice(1);
    return digits.slice(0, 9);
  };

  const setCountryOnField = (root, dial, iso) => {
    if (!root) return;
    const dialInput =
      root.querySelector("[data-stock-supplier-dial]") ||
      root.querySelector("[data-stock-float-supplier-dial]");
    const isoInput =
      root.querySelector("[data-stock-supplier-iso]") ||
      root.querySelector("[data-stock-float-supplier-iso]");
    const flagImg = root.querySelector("[data-stock-flag-img]");
    const dialDisplay = root.querySelector("[data-stock-dial-display]");
    const phoneInput =
      root.querySelector("[data-stock-supplier-phone]") ||
      root.querySelector("[data-stock-float-supplier-phone]");
    if (dialInput && dial) dialInput.value = dial;
    if (isoInput && iso) isoInput.value = iso;
    if (dialDisplay && dial) dialDisplay.textContent = dial;
    if (flagImg && iso) {
      flagImg.src = `/static/img/flags/${String(iso).toLowerCase()}.png`;
    }
    if (phoneInput && phoneInput.value) {
      phoneInput.value = normalizeNationalPhone(phoneInput.value, dial || dialInput?.value || "+254");
    }
  };

  const normalizePhoneInput = (input) => {
    if (!(input instanceof HTMLInputElement)) return "";
    if (
      !input.matches("[data-stock-supplier-phone], [data-stock-float-supplier-phone]")
    ) {
      return input.value;
    }
    const root = input.closest("[data-stock-phone-field]") || input.parentElement;
    const dial =
      root?.querySelector("[data-stock-supplier-dial], [data-stock-float-supplier-dial]")
        ?.value || "+254";
    const start = input.selectionStart;
    const before = input.value;
    const normalized = normalizeNationalPhone(before, dial);
    if (normalized !== before) {
      input.value = normalized;
      if (typeof start === "number") {
        const next = Math.min(normalized.length, start);
        input.setSelectionRange(next, next);
      }
    }
    return normalized;
  };

  const syncRefundAmountVisibility = (root, refundValue) => {
    if (!root) return;
    const show = String(refundValue || "").toLowerCase() === "yes";
    root
      .querySelectorAll("[data-stock-refund-amount-wrap], [data-stock-float-refund-amount-wrap]")
      .forEach((wrap) => {
        wrap.hidden = !show;
        wrap.classList.toggle("is-refund-amount-visible", show);
        if (!show) {
          const amountInput = wrap.querySelector(
            "[data-stock-refund-amount], [data-stock-float-refund-amount]"
          );
          if (amountInput) amountInput.value = "";
        }
      });
  };

  const syncCustomReasonVisibility = (root, reasonValue) => {
    if (!root) return;
    const show = String(reasonValue || "").toLowerCase() === "custom";
    root
      .querySelectorAll("[data-stock-custom-reason-wrap], [data-stock-float-custom-reason-wrap]")
      .forEach((wrap) => {
        wrap.hidden = !show;
        wrap.classList.toggle("is-custom-reason-visible", show);
        if (!show) {
          const customInput = wrap.querySelector(
            "[data-stock-custom-reason], [data-stock-float-custom-reason]"
          );
          if (customInput) customInput.value = "";
        }
      });
  };

  const syncRefundFromSelect = (select) => {
    if (!(select instanceof HTMLSelectElement)) return;
    if (select.matches("[data-stock-float-refund]")) {
      const scope =
        select.closest("[data-stock-float-apply]") ||
        floatRoot ||
        select.parentElement;
      syncRefundAmountVisibility(scope, select.value);
      return;
    }
    if (select.matches("[data-stock-refund]")) {
      const scope =
        select.closest("[data-stock-item-inputs]") ||
        select.closest(".stock-item-inputs") ||
        select.parentElement;
      syncRefundAmountVisibility(scope, select.value);
    }
  };

  const syncCustomReasonFromSelect = (select) => {
    if (!(select instanceof HTMLSelectElement)) return;
    if (select.matches("[data-stock-float-reason]")) {
      const scope =
        select.closest("[data-stock-float-apply]") ||
        floatRoot ||
        select.parentElement;
      syncCustomReasonVisibility(scope, select.value);
      return;
    }
    if (select.matches("[data-stock-reason]")) {
      const scope =
        select.closest("[data-stock-item-inputs]") ||
        select.closest(".stock-item-inputs") ||
        select.parentElement;
      syncCustomReasonVisibility(scope, select.value);
    }
  };

  const writeSupplierMeta = (row, details) => {
    if (!details) return;
    const inputs = getInputsRow(row);
    if (!inputs) return;
    const payment = inputs.querySelector("[data-stock-payment]");
    const name = inputs.querySelector("[data-stock-supplier-name]");
    const phone = inputs.querySelector("[data-stock-supplier-phone]");
    const supplierId = inputs.querySelector("[data-stock-supplier-id]");
    if (payment) payment.value = details.payment;
    if (name) name.value = details.name;
    setCountryOnField(inputs, details.dial, details.iso || "KE");
    if (phone) phone.value = normalizeNationalPhone(details.phone, details.dial || "+254");
    if (supplierId) supplierId.value = details.supplierId ? String(details.supplierId) : "";
  };

  const writeOutMeta = (row, details) => {
    if (!details) return;
    const inputs = getInputsRow(row);
    if (!inputs) return;
    const reason = inputs.querySelector("[data-stock-reason]");
    const customReason = inputs.querySelector("[data-stock-custom-reason]");
    const refund = inputs.querySelector("[data-stock-refund]");
    const amount = inputs.querySelector("[data-stock-refund-amount]");
    if (reason) {
      reason.value = details.reason || "";
      syncCustomReasonFromSelect(reason);
    }
    if (customReason && details.reason === "custom") {
      customReason.value = details.customReason || "";
    }
    if (refund) {
      refund.value = details.refund || "";
      syncRefundFromSelect(refund);
    }
    if (amount && details.refund === "yes") {
      amount.value = details.refundAmount || "";
    }
  };

  const syncSerialQuantity = (row) => {
    if (!tracksSerial(row)) return 0;
    const inputs = getInputsRow(row);
    const serialHidden = inputs?.querySelector("[data-stock-serials]");
    const qtyInput = inputs?.querySelector("[data-stock-qty]");
    const countEl = inputs?.querySelector("[data-stock-serial-count]");
    const serials = collectSerials(row);
    if (serialHidden) serialHidden.value = serials.join("\n");
    if (qtyInput) qtyInput.value = serials.length ? String(serials.length) : "";
    if (countEl) countEl.textContent = String(serials.length);
    updateSerialRemoveButtons(row);
    return serials.length;
  };

  const createSerialRow = (row, { serial = "", enabled = true } = {}) => {
    const list = getInputsRow(row)?.querySelector("[data-stock-serial-list]");
    if (!list) return null;

    const serialRow = document.createElement("div");
    serialRow.className = "stock-serial-row";

    const wrap = document.createElement("div");
    wrap.className = "stock-serial-input-wrap";
    if (mode === "out" || mode === "request") {
      wrap.setAttribute("data-serial-search-root", "");
    }
    serialRow.appendChild(wrap);

    const input = document.createElement("input");
    input.type = "text";
    input.placeholder =
      mode === "out"
        ? "Search serial to stock out"
        : mode === "request"
          ? "Search serial to transfer"
          : "Enter serial number";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.setAttribute("data-stock-serial-input", "");
    input.setAttribute("data-stock-field", "");
    if (mode === "out" || mode === "request") {
      input.setAttribute("data-serial-search", "");
    }
    input.value = serial;
    input.disabled = !enabled;
    wrap.appendChild(input);

    if (mode === "out" || mode === "request") {
      const suggest = document.createElement("div");
      suggest.className = "stock-supplier-suggest";
      suggest.setAttribute("data-serial-suggest", "");
      suggest.hidden = true;
      wrap.appendChild(suggest);
    }

    const removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.className = "stock-serial-remove";
    removeBtn.setAttribute("data-stock-serial-remove", "");
    removeBtn.setAttribute("aria-label", "Remove serial");
    removeBtn.hidden = true;
    removeBtn.innerHTML = '<i data-lucide="x" aria-hidden="true"></i>';
    serialRow.appendChild(removeBtn);

    list.insertBefore(serialRow, list.firstChild);
    window.MyShopSerialScan?.enhance?.(serialRow);
    refreshIcons();
    updateSerialRemoveButtons(row);
    return input;
  };

  const resetSerialList = (row) => {
    const inputs = getInputsRow(row);
    const scanned = getInlineSerialScanned(row);
    const entry = getInlineSerialEntry(row);
    if (scanned) {
      scanned.innerHTML = "";
      scanned.hidden = true;
      if (entry) {
        entry.value = "";
        entry.classList.remove("is-duplicate");
        delete entry.dataset.serialBlocked;
      }
      inlineCommitState.set(row, { busy: false, lastSerial: "", lastAt: 0 });
    } else {
      const list = inputs?.querySelector("[data-stock-serial-list]");
      if (list) {
        list.innerHTML = "";
        createSerialRow(row, { enabled: row.classList.contains("is-open") });
      }
    }
    const countEl = inputs?.querySelector("[data-stock-serial-count]");
    if (countEl) countEl.textContent = "0";
    const serialHidden = inputs?.querySelector("[data-stock-serials]");
    if (serialHidden) serialHidden.value = "";
    const qtyInput = inputs?.querySelector("[data-stock-qty]");
    if (qtyInput) qtyInput.value = "";
  };

  const refreshRowState = (row) => {
    syncSerialQuantity(row);
    syncFilled(row);
    renderSummary();
  };

  const focusInlineSerialEntry = (row) => {
    getInlineSerialEntry(row)?.focus?.();
  };

  const addSerialRow = (row) => {
    if (usesInlineSerialScanned(row)) {
      focusInlineSerialEntry(row);
      return getInlineSerialEntry(row);
    }
    const input = createSerialRow(row, { enabled: row.classList.contains("is-open") });
    refreshRowState(row);
    input?.focus();
    return input;
  };

  const getQty = (row) => {
    if (tracksSerial(row)) return syncSerialQuantity(row);
    const input = getInputsRow(row)?.querySelector("[data-stock-qty]");
    const value = Number(input?.value || 0);
    return Number.isFinite(value) && value > 0 ? value : 0;
  };

  const rowHasBuyingPrice = (row) => {
    if (!stockReq.in.buying_price) return true;
    const raw = (getInputsRow(row)?.querySelector("[data-stock-buying-price]")?.value || "").trim();
    if (!raw) return false;
    const n = Number(raw);
    // Entered unit price (decimals allowed; 0 allowed if explicitly typed).
    return Number.isFinite(n) && n >= 0;
  };

  const rowHasSupplierDetails = (row) => {
    if (!stockReq.in.supplier && !stockReq.in.payment_status) return true;
    const inputs = getInputsRow(row);
    if (!inputs) return false;
    const payment = (inputs.querySelector("[data-stock-payment]")?.value || "").trim();
    const name = (inputs.querySelector("[data-stock-supplier-name]")?.value || "").trim();
    const phone = (inputs.querySelector("[data-stock-supplier-phone]")?.value || "").trim();
    const dial = (inputs.querySelector("[data-stock-supplier-dial]")?.value || "").trim();
    const supplierOk =
      !stockReq.in.supplier || Boolean(name && phone && dial);
    const paymentOk = !stockReq.in.payment_status || Boolean(payment);
    return supplierOk && paymentOk;
  };

  const rowHasOutDetails = (row) => {
    if (!stockReq.out.reason && !stockReq.out.refund) return true;
    const inputs = getInputsRow(row);
    if (!inputs) return false;
    const reason = (inputs.querySelector("[data-stock-reason]")?.value || "").trim().toLowerCase();
    const refund = (inputs.querySelector("[data-stock-refund]")?.value || "").trim().toLowerCase();
    if (stockReq.out.reason && !reason) return false;
    if (reason === "custom") {
      const custom = (inputs.querySelector("[data-stock-custom-reason]")?.value || "").trim();
      if (!custom) return false;
    }
    if (stockReq.out.refund) {
      if (refund !== "yes" && refund !== "no") return false;
      if (refund === "yes") {
        const amount = Number(inputs.querySelector("[data-stock-refund-amount]")?.value || 0);
        return (
          Number.isFinite(amount) &&
          amount > 0 &&
          Math.abs(amount - Math.round(amount * 100) / 100) < 1e-9
        );
      }
    }
    return true;
  };

  const rowReadyToPark = (row) => {
    const qty = getQty(row);
    if (mode === "in") {
      if (!qty) return false;
      if (stockReq.in.buying_price && !rowHasBuyingPrice(row)) return false;
      return true;
    }
    return qty > 0;
  };

  const rowIncompleteReason = (row) => {
    if (mode !== "in") return null;
    const qty = getQty(row);
    const hasPrice = rowHasBuyingPrice(row);
    if (qty > 0 && !hasPrice) return "price";
    if (hasPrice && qty === 0) return "qty";
    return null;
  };

  const focusIncompleteItem = (row, reason) => {
    setRowOpen(row, true);
    row.scrollIntoView({ behavior: "smooth", block: "center" });
    const inputs = getInputsRow(row);
    if (reason === "price") {
      inputs?.querySelector("[data-stock-buying-price]")?.focus();
      setApplyStatus("Enter unit buying price before moving to another item.", true);
      return;
    }
    const qtyFocus =
      inputs?.querySelector("[data-stock-serial-input]") ||
      inputs?.querySelector("[data-stock-qty]");
    qtyFocus?.focus();
    setApplyStatus("Enter quantity or serial numbers before moving to another item.", true);
  };

  const parkSelectedRow = (row) => {
    const inputs = getInputsRow(row);
    const parked = parkedRoot();
    const wrap = parked?.closest?.(".buy-stock-simple-parked");
    if (!row || !inputs || !parked) return;
    if (wrap) wrap.hidden = false;
    const nested = inputs.parentElement === row;
    if (parked.contains(row)) {
      if (!nested && row.nextElementSibling !== inputs) {
        parked.insertBefore(inputs, row.nextSibling);
      }
    } else if (nested) {
      parked.insertBefore(row, parked.firstElementChild);
    } else {
      parked.insertBefore(row, parked.firstElementChild);
      parked.insertBefore(inputs, row.nextSibling);
    }
    row.classList.add("is-selected");
    delete row.dataset.stockRowSynced;
    syncParkedVisibility();
    syncItemRemoveControls(row);
  };

  const moveItemPairToTop = (row) => {
    const inputs = getInputsRow(row);
    if (!row || !inputs) return;
    const parked = parkedRoot();
    const simpleParked = parked?.closest?.(".buy-stock-simple-parked");
    // Simple buy-stock: selected items live in the stack above search results.
    if (simpleParked && (simpleCatalog || getQty(row) > 0)) {
      parkSelectedRow(row);
      return;
    }
    const nested = inputs.parentElement === row;
    const parent = row.parentElement;
    if (!parent) return;
    const anchor = parent.firstElementChild;
    if (!anchor || anchor === row) {
      if (!nested && row.nextElementSibling !== inputs) {
        parent.insertBefore(inputs, row.nextSibling);
      }
      return;
    }
    parent.insertBefore(row, anchor);
    if (!nested) parent.insertBefore(inputs, row.nextSibling);
  };

  const moveItemPairToBottom = (row) => {
    const inputs = getInputsRow(row);
    const parent = row?.parentElement;
    if (!parent || !inputs) return;
    const nested = inputs.parentElement === row;
    parent.appendChild(row);
    if (!nested) parent.appendChild(inputs);
  };

  const clearEmptyOpenRow = (row) => {
    if (tracksSerial(row)) resetSerialList(row);
    clearItemMeta(row);
    getInputsRow(row)
      ?.querySelectorAll("[data-stock-field]")
      .forEach((field) => {
        if (
          field.matches(
            "[data-stock-serial-input], [data-stock-serials], [data-stock-buying-price], [data-stock-payment], [data-stock-supplier-name], [data-stock-supplier-dial], [data-stock-supplier-phone]"
          )
        ) {
          return;
        }
        if (field.type === "hidden" && !field.matches("[data-stock-qty]")) return;
        if (field.matches("[data-stock-reason]") && mode === "out") {
          field.value = "custom";
          return;
        }
        if (field.tagName === "SELECT") field.value = "";
        else field.value = "";
      });
    const reason = getInputsRow(row)?.querySelector("[data-stock-reason]");
    if (reason) syncCustomReasonFromSelect(reason);
    const countEl = getInputsRow(row)?.querySelector("[data-stock-serial-count]");
    if (countEl) countEl.textContent = "0";
  };

  const syncParkedVisibility = () => {
    const root = parkedRoot();
    const wrap = root?.closest(".buy-stock-simple-parked");
    if (wrap) wrap.hidden = !root?.querySelector("[data-item-row]");
    const addAnother = panel.querySelector("[data-stock-add-another]");
    if (addAnother) {
      const hasSelected = Boolean(root?.querySelector("[data-item-row]"));
      const collapsed = panel.classList.contains("is-picker-collapsed");
      addAnother.hidden = !hasSelected || !collapsed;
    }
    if (
      simpleCatalog &&
      panel.classList.contains("is-picker-collapsed") &&
      !root?.querySelector("[data-item-row]")
    ) {
      panel.dispatchEvent(new CustomEvent("stock-catalog:expand-picker"));
    }
  };

  const syncItemRemoveControls = (row) => {
    if (!row) return;
    const show =
      row.classList.contains("is-open") ||
      row.classList.contains("is-filled") ||
      row.classList.contains("is-selected") ||
      isParkedRow(row);
    row.querySelectorAll("[data-stock-item-remove]").forEach((btn) => {
      btn.hidden = !show;
    });
    row.querySelectorAll(".buy-stock-pick-select").forEach((btn) => {
      btn.hidden = show;
    });
  };

  const shouldDetachItemRow = (row) =>
    isParkedRow(row) || (simpleCatalog && row.classList.contains("is-selected"));

  const notifyCatalogChange = () => {
    document.dispatchEvent(new CustomEvent("stock-catalog:rendered"));
  };

  const removeItemRow = (row, { silent = false } = {}) => {
    if (!row) return;
    const inputs = getInputsRow(row);
    const detach = shouldDetachItemRow(row);
    if (tracksSerial(row)) resetSerialList(row);
    clearItemMeta(row);
    inputs?.querySelectorAll("[data-stock-field]").forEach((field) => {
      if (field.matches("[data-stock-reason]") && mode === "out") {
        field.value = "custom";
        return;
      }
      if (field.tagName === "SELECT") field.value = "";
      else if (field.type !== "hidden" || field.matches("[data-stock-qty]")) {
        field.value = "";
      }
    });
    const reason = inputs?.querySelector("[data-stock-reason]");
    if (reason) syncCustomReasonFromSelect(reason);
    const countEl = inputs?.querySelector("[data-stock-serial-count]");
    if (countEl) countEl.textContent = "0";
    row.classList.remove("is-selected", "is-filled", "is-open");
    delete row.dataset.stockRowSynced;
    setRowOpen(row, false);
    syncFilled(row);

    if (detach) {
      row.remove();
      if (inputs && inputs.isConnected && !row.contains(inputs)) {
        inputs.remove();
      }
      syncParkedVisibility();
      notifyCatalogChange();
    } else {
      syncItemRemoveControls(row);
    }
    if (!silent) setApplyStatus("Item removed.");
  };

  const closeAndParkRow = (row) => {
    const incomplete = rowIncompleteReason(row);
    if (incomplete) {
      // Allow dismissing a partial selection instead of trapping the user.
      if (simpleCatalog) {
        parkSelectedRow(row);
        setRowOpen(row, true, { focus: false });
        return true;
      }
      removeItemRow(row);
      return true;
    }
    if (rowReadyToPark(row)) {
      // Fill meta from float only when this item still needs details.
      if (mode === "in" && !rowHasSupplierDetails(row)) {
        const details = readFloatDetails();
        const supplierOk =
          !stockReq.in.supplier ||
          Boolean(details.name && details.dial && details.phone);
        const paymentOk = !stockReq.in.payment_status || Boolean(details.payment);
        if (supplierOk && paymentOk) {
          appliedDetails = details;
          writeSupplierMeta(row, details);
        } else if (appliedDetails) {
          writeSupplierMeta(row, appliedDetails);
        }
      }
      if (mode === "out" && !rowHasOutDetails(row)) {
        const details = readFloatDetails();
        const reasonOk =
          (!stockReq.out.reason || Boolean(details.reason)) &&
          (details.reason !== "custom" || Boolean(details.customReason));
        const refundOk =
          !stockReq.out.refund ||
          ((details.refund === "yes" || details.refund === "no") &&
            (details.refund !== "yes" ||
              (Number.isFinite(Number(details.refundAmount)) &&
                Number(details.refundAmount) > 0 &&
                Math.abs(
                  Number(details.refundAmount) -
                    Math.round(Number(details.refundAmount) * 100) / 100
                ) < 1e-9)));
        if (reasonOk && refundOk) {
          appliedDetails = details;
          writeOutMeta(row, details);
        } else if (appliedDetails) {
          writeOutMeta(row, appliedDetails);
        }
      }
      if (simpleCatalog) {
        parkSelectedRow(row);
        setRowOpen(row, true, { focus: false });
      } else {
        setRowOpen(row, false);
        moveItemPairToTop(row);
      }
      syncFilled(row);
      window.setTimeout(() => {
        const searchInput = panel.querySelector("[data-item-search]");
        if (searchInput && String(searchInput.value || "").trim()) {
          searchInput.value = "";
          searchInput.dispatchEvent(new Event("search", { bubbles: true }));
        }
      }, 0);
      return true;
    }
    if (simpleCatalog) {
      parkSelectedRow(row);
      setRowOpen(row, true, { focus: false });
      syncFilled(row);
      return true;
    }
    setRowOpen(row, false);
    if (getQty(row) === 0 && !(mode === "in" && rowHasBuyingPrice(row))) {
      clearEmptyOpenRow(row);
    }
    syncFilled(row);
    return true;
  };

  const syncBuyPriceGhost = (input) => {
    if (!(input instanceof HTMLInputElement)) return;
    if (!input.matches("[data-stock-buying-price]")) return;
    const wrap = input.closest(".stock-buy-price-wrap");
    if (!wrap) return;
    const filled = Boolean(String(input.value || "").trim());
    wrap.classList.toggle("is-filled", filled);
    const ghost = wrap.querySelector(".stock-buy-price-ghost");
    if (ghost) ghost.hidden = filled;
  };

  // Keep prev-price ghost in sync on every keystroke (capture so nothing misses it).
  panel.addEventListener(
    "input",
    (event) => {
      const target = event.target;
      if (target instanceof HTMLInputElement && target.matches("[data-stock-buying-price]")) {
        syncBuyPriceGhost(target);
      }
    },
    true
  );

  const setFieldsEnabled = (row, enabled) => {
    const inputs = getInputsRow(row);
    inputs?.querySelectorAll("[data-stock-field]").forEach((field) => {
      field.disabled = !enabled;
    });
    inputs?.querySelectorAll("[data-stock-country-trigger]").forEach((btn) => {
      btn.disabled = !enabled;
    });
  };

  const setRowOpen = (row, open, { focus = true } = {}) => {
    const inputs = getInputsRow(row);
    // Simple buy-stock: parked items keep qty / unit buy visible in the list.
    const show = Boolean(open);
    row.classList.toggle("is-open", show);
    row.setAttribute("aria-expanded", String(show));
    if (inputs) inputs.hidden = !show;
    setFieldsEnabled(row, show);
    if (show) {
      inputs
        ?.querySelectorAll("[data-stock-buying-price]")
        .forEach((input) => syncBuyPriceGhost(input));
      const refundSelect = inputs?.querySelector("[data-stock-refund]");
      if (refundSelect) syncRefundFromSelect(refundSelect);
      // Never steal focus during catalog live-search re-renders, or while the
      // user is still typing in the item search box.
      if (open && focus) {
        const active = document.activeElement;
        const searchBusy =
          active instanceof Element &&
          (active.matches?.("[data-item-search]") ||
            Boolean(active.closest?.("[data-item-search]")));
        if (!searchBusy) {
          const focusTarget =
            inputs?.querySelector("[data-stock-qty]:not([type='hidden'])") ||
            inputs?.querySelector("[data-stock-buying-price]") ||
            inputs?.querySelector("[data-stock-serial-input]");
          focusTarget?.focus();
        }
      }
      refreshRowState(row);
    }
    syncItemRemoveControls(row);
  };

  const focusItemSearch = () => {
    const searchInput = panel.querySelector("[data-item-search]");
    searchInput?.focus();
  };

  const syncFilled = (row) => {
    const qty = getQty(row);
    const filled = qty > 0;
    row.classList.toggle("is-filled", filled);
    syncItemRemoveControls(row);

    const current = Number(row.dataset.itemStock || 0);
    const qtyEl = row.querySelector("[data-stock-display-qty]");
    const balanceEl = row.querySelector("[data-stock-display-balance]");

    if (qtyEl) {
      qtyEl.classList.remove("is-projected", "is-projected-out", "is-empty");
      qtyEl.textContent = String(current);
      if (current === 0) qtyEl.classList.add("is-empty");
    }

    if (balanceEl) {
      balanceEl.classList.remove("is-projected-out", "is-empty");
      if (filled && mode === "out") {
        const balance = Math.max(0, current - qty);
        balanceEl.textContent = String(balance);
        balanceEl.hidden = false;
        balanceEl.removeAttribute("aria-hidden");
        balanceEl.title = `After removing ${qty}`;
        if (balance === 0) balanceEl.classList.add("is-empty");
        balanceEl.classList.add("is-projected-out");
      } else {
        balanceEl.textContent = "—";
        balanceEl.hidden = true;
        balanceEl.setAttribute("aria-hidden", "true");
        balanceEl.removeAttribute("title");
      }
    }

    if (!qtyEl) return;

    if (filled && mode === "in") {
      const total = current + qty;
      qtyEl.textContent = `${current} + ${qty} = ${total}`;
      qtyEl.title = `Was ${current}, adding ${qty}`;
      qtyEl.classList.add("is-projected");
    } else if (!balanceEl) {
      qtyEl.removeAttribute("title");
    }
  };

  const parkedRoot = () => document.querySelector("[data-stock-parked]");

  const isParkedRow = (row) => {
    const root = parkedRoot();
    return Boolean(root && row && root.contains(row));
  };

  const collectReady = () =>
    rows()
      .map((row) => {
        const qty = getQty(row);
        if (!qty) return null;
        return {
          row,
          id: row.dataset.itemId,
          name: row.dataset.itemName || "Item",
          quantity: qty,
          held: isParkedRow(row),
        };
      })
      .filter(Boolean);

  const selectedItemRows = () => {
    if (!simpleCatalog) return [];
    return rows().filter(
      (row) => isParkedRow(row) || row.classList.contains("is-selected")
    );
  };

  // Every line in Your items must have qty + buying price before stock-in.
  const findIncompleteSelectedItem = () => {
    if (!simpleCatalog || mode !== "in") return null;
    for (const row of selectedItemRows()) {
      const name = row.dataset.itemName || "Item";
      const qty = getQty(row);
      const hasPrice = rowHasBuyingPrice(row);
      if (!qty && !hasPrice) continue;
      if (!qty) {
        return {
          row,
          name,
          reason: "qty",
          message: `Enter quantity first — for ${name}.`,
        };
      }
      if (!hasPrice) {
        return {
          row,
          name,
          reason: "price",
          message: `Enter unit buying price first — for ${name}.`,
        };
      }
    }
    return null;
  };

  const focusIncompleteSelectedItem = (issue) => {
    if (!issue?.row) return false;
    setRowOpen(issue.row, true, { focus: false });
    issue.row.scrollIntoView({ behavior: "smooth", block: "center" });
    const inputs = getInputsRow(issue.row);
    const focusEl =
      issue.reason === "price"
        ? inputs?.querySelector("[data-stock-buying-price]")
        : inputs?.querySelector("[data-stock-serial-input]") ||
          inputs?.querySelector("[data-stock-qty]:not([type='hidden'])") ||
          inputs?.querySelector("[data-stock-qty]");
    return blockSubmit(issue.message, focusEl || issue.row);
  };

  const isCatalogBusy = () =>
    catalogBusy || panel.getAttribute("data-stock-catalog-busy") === "1";

  const setApplyStatus = (message, isError = false) => {
    if (!applyStatus) return;
    if (!message) {
      applyStatus.hidden = true;
      applyStatus.textContent = "";
      applyStatus.classList.remove("is-error", "is-ready");
      return;
    }
    applyStatus.hidden = false;
    applyStatus.textContent = message;
    applyStatus.classList.toggle("is-error", isError);
    applyStatus.classList.toggle(
      "is-ready",
      !isError && /^Ready to /i.test(String(message))
    );
  };

  const floatSupplierReady = () => {
    if (mode !== "in") return false;
    const details = readFloatDetails();
    if (
      stockReq.in.supplier &&
      !(
        details.name &&
        details.dial &&
        details.phone &&
        details.phone.length === 9
      )
    ) {
      return false;
    }
    if (stockReq.in.payment_status && !details.payment) return false;
    return true;
  };

  const supplierCoreReady = () => {
    if (mode !== "in") return false;
    if (!stockReq.in.supplier) return true;
    const details = readFloatDetails();
    return Boolean(
      details.name &&
        details.dial &&
        details.phone &&
        details.phone.length === 9
    );
  };

  const floatOutReady = () => {
    if (mode !== "out") return false;
    const details = readFloatDetails();
    if (stockReq.out.reason && !details.reason) return false;
    if (details.reason === "custom" && !details.customReason) return false;
    if (stockReq.out.refund) {
      if (details.refund !== "yes" && details.refund !== "no") return false;
      if (details.refund === "yes") {
        const amount = Number(details.refundAmount);
        return (
          Number.isFinite(amount) &&
          amount > 0 &&
          Math.abs(amount - Math.round(amount * 100) / 100) < 1e-9
        );
      }
    }
    return true;
  };

  const canSubmitStockIn = (ready) => {
    if (!ready.length) return false;
    if (findIncompleteSelectedItem()) return false;
    if (!floatSupplierReady()) return false;
    if (!ready.every((item) => rowHasBuyingPrice(item.row))) return false;
    return ready.every((item) => rowHasSupplierDetails(item.row));
  };

  const canSubmitStockOut = (ready) => {
    if (!ready.length) return false;
    if (!floatOutReady()) return false;
    return ready.every((item) => rowHasOutDetails(item.row));
  };

  const autoApplyDetailsToReady = ({ silent = true } = {}) => {
    const ready = collectReady();
    if (!ready.length) return 0;
    if (mode === "in") {
      if (stockReq.in.supplier && !supplierCoreReady()) return 0;
      const details = readFloatDetails();
      appliedDetails = details.payment ? details : appliedDetails;
      ready.forEach((item) => writeSupplierMeta(item.row, details));
      if (!silent) {
        if (floatSupplierReady()) {
          setApplyStatus(
            `Supplier details applied to ${ready.length} item(s).`
          );
        } else if (stockReq.in.payment_status && !details.payment) {
          setApplyStatus(
            "Details applied. Select payment status to submit.",
            true
          );
        } else {
          setApplyStatus(`Details applied to ${ready.length} item(s).`);
        }
      }
      return ready.length;
    }
    if (mode === "out") {
      if ((stockReq.out.reason || stockReq.out.refund) && !floatOutReady()) {
        return 0;
      }
      const details = readFloatDetails();
      appliedDetails = details;
      ready.forEach((item) => writeOutMeta(item.row, details));
      if (!silent) {
        setApplyStatus(
          `Stock-out details applied to ${ready.length} item(s).`
        );
      }
      return ready.length;
    }
    return 0;
  };

  const revealAndFocus = (el) => {
    if (!el) return;
    if (floatRoot) {
      floatRoot.classList.remove("is-collapsed");
      floatRoot
        .querySelector("[data-stock-float-toggle]")
        ?.setAttribute("aria-expanded", "true");
    }
    if (applyPanel) applyPanel.hidden = false;
    try {
      el.scrollIntoView({ behavior: "smooth", block: "center", inline: "nearest" });
    } catch (_err) {
      /* ignore */
    }
    window.setTimeout(() => {
      try {
        el.focus({ preventScroll: true });
      } catch (_err) {
        el.focus?.();
      }
    }, 180);
  };

  const detailsPanelLabel = simpleCatalog ? "supplier section" : "submit panel";

  const blockSubmit = (message, focusEl) => {
    setApplyStatus(message, true);
    pushStockSubmitToast(message);
    revealAndFocus(focusEl);
    return true;
  };

  const getSerialBlockIssue = (ready) => {
    for (const item of ready) {
      if (!tracksSerial(item.row)) continue;
      const blocked = getInlineSerialScanned(item.row)?.querySelector(
        "li.is-already-in-stock, li[data-serial-blocked='1']"
      );
      if (blocked) {
        return {
          message: `Remove blocked serial first — for ${item.name}.`,
          el: blocked,
          row: item.row,
        };
      }
      const pending = String(getInlineSerialEntry(item.row)?.value || "").trim();
      if (pending) {
        return {
          message: `Press Enter to add the pending serial first — for ${item.name}.`,
          el: getInlineSerialEntry(item.row),
          row: item.row,
        };
      }
      if (!collectSerials(item.row).length) {
        return {
          message: `Scan serial numbers first — for ${item.name}.`,
          el:
            getInlineSerialEntry(item.row) ||
            getInputsRow(item.row)?.querySelector("[data-stock-serial-input]") ||
            item.row,
          row: item.row,
        };
      }
    }
    return null;
  };

  const focusFirstIncomplete = (ready) => {
    if (isCatalogBusy()) {
      return blockSubmit(
        "Wait — items are still loading. Try again in a moment.",
        submitBtn || floatRoot
      );
    }
    const incompleteSelected = findIncompleteSelectedItem();
    if (incompleteSelected) {
      return focusIncompleteSelectedItem(incompleteSelected);
    }
    if (!ready.length) {
      const parkedCount = parkedRoot()?.querySelectorAll("[data-item-row][data-item-id]").length || 0;
      return blockSubmit(
        simpleCatalog
          ? parkedCount
            ? "Enter quantity and buying price on your items."
            : "Add items first — search and tap Add."
          : "Add items first — enter quantity on at least one item.",
        panel.querySelector("[data-item-search]") ||
          panel.querySelector("[data-stock-qty]") ||
          panel
      );
    }
    const serialIssue = getSerialBlockIssue(ready);
    if (serialIssue) {
      setRowOpen(serialIssue.row, true);
      return blockSubmit(serialIssue.message, serialIssue.el);
    }
    if (
      mode === "request" &&
      stockReq.request.note &&
      !(floatNote?.value || "").trim()
    ) {
      return blockSubmit(
        `Enter a transfer note first — in ${detailsPanelLabel}.`,
        floatNote
      );
    }
    if (mode === "in") {
      autoApplyDetailsToReady({ silent: true });
      const details = readFloatDetails();
      if (stockReq.in.supplier) {
        if (!details.phone || details.phone.length !== 9) {
          return blockSubmit(
            `Enter supplier phone first — in ${detailsPanelLabel}.`,
            floatSupplierPhone
          );
        }
        if (!details.name) {
          return blockSubmit(
            `Enter supplier name first — in ${detailsPanelLabel}.`,
            floatSupplierName
          );
        }
      }
      if (stockReq.in.payment_status && !details.payment) {
        return blockSubmit(
          `Select payment status first — in ${detailsPanelLabel}.`,
          floatPayment
        );
      }
      const missingPrice = ready.find((item) => !rowHasBuyingPrice(item.row));
      if (missingPrice) {
        setRowOpen(missingPrice.row, true);
        return blockSubmit(
          `Enter unit buying price first — for ${missingPrice.name}.`,
          getInputsRow(missingPrice.row)?.querySelector("[data-stock-buying-price]") ||
            missingPrice.row
        );
      }
      if (!ready.every((item) => rowHasSupplierDetails(item.row))) {
        return blockSubmit(
          `Apply supplier details first — use ${detailsPanelLabel}.`,
          floatPayment || floatSupplierPhone
        );
      }
      if (requiresLoginCode && !loginVerified) {
        return blockSubmit(
          "Enter staff ID first — 6-digit verification below.",
          loginCodeInput
        );
      }
    }
    if (mode === "out") {
      autoApplyDetailsToReady({ silent: true });
      const details = readFloatDetails();
      if (stockReq.out.reason && !details.reason) {
        return blockSubmit(
          `Choose stock-out reason first — in ${detailsPanelLabel}.`,
          floatReason
        );
      }
      if (details.reason === "custom" && !details.customReason) {
        return blockSubmit(
          `Enter a custom reason first — in ${detailsPanelLabel}.`,
          floatCustomReason
        );
      }
      if (stockReq.out.refund) {
        if (details.refund !== "yes" && details.refund !== "no") {
          return blockSubmit(
            `Choose refund option first — in ${detailsPanelLabel}.`,
            floatRefund
          );
        }
        if (details.refund === "yes") {
          const amount = Number(details.refundAmount);
          if (
            !Number.isFinite(amount) ||
            amount <= 0 ||
            Math.abs(amount - Math.round(amount * 100) / 100) >= 1e-9
          ) {
            return blockSubmit(
              "Enter refund amount first — amount greater than zero, up to 2 decimals.",
              floatRefundAmount
            );
          }
        }
      }
      const missingOut = ready.find((item) => !rowHasOutDetails(item.row));
      if (missingOut) {
        setRowOpen(missingOut.row, true);
        return blockSubmit(
          `Complete stock-out details first — in ${detailsPanelLabel}.`,
          floatReason
        );
      }
    }
    return false;
  };

  const setLoginStatus = (message, { ok = false, error = false } = {}) => {
    if (!loginStatusEl) return;
    loginStatusEl.textContent =
      message || (simpleCatalog ? "" : "Enter an active staff member’s 6-digit ID to stock in.");
    loginStatusEl.classList.toggle("is-ok", ok);
    loginStatusEl.classList.toggle("is-error", error);
  };

  const verifyLoginCode = async () => {
    if (!requiresLoginCode) return true;
    const code = (loginCodeInput?.value || "").trim();
    const current = ++loginVerifySeq;
    if (code.length < 6) {
      loginVerified = false;
      setLoginStatus(
        code.length
          ? `Enter ${6 - code.length} more digit${6 - code.length === 1 ? "" : "s"}.`
          : ""
      );
      if (submitBtn) {
        const ready = collectReady();
        submitBtn.disabled = ready.length === 0 || isCatalogBusy();
      }
      return false;
    }
    if (!/^\d{6}$/.test(code)) {
      loginVerified = false;
      setLoginStatus("Staff ID must be exactly 6 digits.", { error: true });
      if (submitBtn) {
        const ready = collectReady();
        submitBtn.disabled = ready.length === 0 || isCatalogBusy();
      }
      return false;
    }
    if (!verifyLoginUrl) {
      loginVerified = false;
      setLoginStatus("Verification is unavailable. Refresh and try again.", {
        error: true,
      });
      if (submitBtn) {
        const ready = collectReady();
        submitBtn.disabled = ready.length === 0 || isCatalogBusy();
      }
      return false;
    }

    try {
      const body = new URLSearchParams({ login_code: code });
      const { response, data } = await postWithCsrfRetry(verifyLoginUrl, {
        method: "POST",
        headers: { Accept: "application/json" },
        body,
      });
      if (current !== loginVerifySeq) return false;
      if (!response.ok || !data.ok) {
        loginVerified = false;
        setLoginStatus(data.error || "Not a valid active staff ID.", {
          error: true,
        });
        if (submitBtn) {
          const ready = collectReady();
          submitBtn.disabled = ready.length === 0 || isCatalogBusy();
        }
        return false;
      }
      loginVerified = true;
      staffAllocatedToShop = data.allocated_to_shop !== false;
      staffName = data.name || "";
      staffAllocatedShopNames = Array.isArray(data.allocated_shop_names)
        ? data.allocated_shop_names.filter(Boolean)
        : [];
      activeShopName = data.shop_name || activeShopName || "this shop";
      if (staffAllocatedToShop === false) {
        setLoginStatus(
          `${staffName || "Staff member"} is not allocated to ${activeShopName}. Confirm purchase to continue.`,
          { error: true }
        );
        renderSummary();
        return true;
      }
      setLoginStatus(
        `Verified: ${data.name || "staff"} (${data.employee_id || code}).`,
        { ok: true }
      );
      renderSummary();
      queueAutoStockInAndPrint();
      return true;
    } catch (_error) {
      if (current !== loginVerifySeq) return false;
      loginVerified = false;
      setLoginStatus("Could not verify staff ID. Try again.", { error: true });
      if (submitBtn) {
        const ready = collectReady();
        submitBtn.disabled = ready.length === 0 || isCatalogBusy();
      }
      return false;
    }
  };

  const renderSummary = () => {
    autoApplyDetailsToReady({ silent: true });
    const ready = collectReady();
    const units = ready.reduce((sum, item) => sum + item.quantity, 0);
    const heldCount = ready.filter((item) => item.held).length;
    const hasReady = ready.length > 0;
    const busy = isCatalogBusy();

    const parkedCount = parkedRoot()?.querySelectorAll("[data-item-row][data-item-id]").length || 0;
    if (emptyEl) emptyEl.hidden = hasReady || (simpleCatalog && parkedCount > 0);
    if (heldEl) {
      heldEl.hidden = heldCount === 0;
      if (heldCountEl) heldCountEl.textContent = String(heldCount);
    }
    if (summaryEl) summaryEl.hidden = true;
    if (linesEl) linesEl.hidden = simpleCatalog || !hasReady;
    if (clearBtn) clearBtn.hidden = simpleCatalog ? parkedCount === 0 : !hasReady;
    if (cartCountEl) {
      cartCountEl.textContent = parkedCount ? String(parkedCount) : "";
      cartCountEl.hidden = parkedCount === 0;
    }
    if (applyPanel) {
      applyPanel.hidden = !(
        mode === "in" ||
        mode === "out" ||
        (mode === "request" && floatNote)
      );
    }
    if (submitBtn) {
      // Keep clickable with selected lines so missing qty/price can be focused.
      const canAttemptSubmit =
        simpleCatalog && mode === "in" ? parkedCount > 0 || hasReady : hasReady;
      submitBtn.disabled = !canAttemptSubmit || busy;
      submitBtn.classList.toggle("is-catalog-busy", busy);
    }
    if (submitLabelEl) {
      submitLabelEl.textContent = hasReady
        ? `Buy ${ready.length} item${ready.length === 1 ? "" : "s"}`
        : "Buy items";
    }
    if (readyCountEl) readyCountEl.textContent = String(ready.length);
    if (readyUnitsEl) readyUnitsEl.textContent = String(units);

    if (mode === "in") {
      const incompleteSelected = findIncompleteSelectedItem();
      if (!hasReady) {
        if (simpleCatalog) {
          if (incompleteSelected) {
            setApplyStatus(
              incompleteSelected.reason === "price"
                ? `Enter buying price for ${incompleteSelected.name}.`
                : `Enter quantity for ${incompleteSelected.name}.`,
              true
            );
          } else {
            setApplyStatus(
              parkedCount
                ? "Enter qty and buying price on your items."
                : "Search and add items to buy."
            );
          }
        } else {
          const needs =
            [
              stockReq.in.supplier ? "supplier" : "",
              stockReq.in.payment_status ? "payment" : "",
              stockReq.in.buying_price ? "unit buying price" : "",
            ].filter(Boolean);
          setApplyStatus(
            needs.length
              ? `Add item quantities, then enter ${needs.join(", ")}.`
              : "Add item quantities to stock in."
          );
        }
      } else if (incompleteSelected) {
        setApplyStatus(
          incompleteSelected.reason === "price"
            ? `Enter buying price for ${incompleteSelected.name}.`
            : `Enter quantity for ${incompleteSelected.name}.`,
          true
        );
      } else if (stockReq.in.supplier && !supplierCoreReady()) {
        setApplyStatus(
          simpleCatalog
            ? "Enter supplier phone and name."
            : "Enter supplier phone and name — details apply to all ready items.",
          true
        );
      } else if (!floatSupplierReady()) {
        setApplyStatus(
          stockReq.in.payment_status
            ? "Select payment status."
            : "Complete supplier details.",
          true
        );
      } else if (!ready.every((item) => rowHasBuyingPrice(item.row))) {
        setApplyStatus(
          simpleCatalog ? "Enter a buying price on each item." : "Enter unit buying price on every stocked item.",
          true
        );
      } else if (requiresLoginCode && loginVerified && staffAllocatedToShop === false) {
        setApplyStatus(
          `${staffName || "Staff member"} is not allocated to ${activeShopName}. Confirm purchase to continue.`,
          true
        );
      } else if (requiresLoginCode && !loginVerified) {
        setApplyStatus(
          simpleCatalog ? "Enter staff ID to confirm." : "Item details complete. Enter a valid staff ID to stock in."
        );
      } else {
        setApplyStatus(
          simpleCatalog
            ? form.hasAttribute("data-supplier-print")
              ? `Verified — recording ${ready.length} item${ready.length === 1 ? "" : "s"}…`
              : `Ready to buy ${ready.length} item${ready.length === 1 ? "" : "s"}.`
            : `Ready to stock in ${ready.length} item(s).`
        );
      }
    } else if (mode === "out") {
      if (!hasReady) {
        const needs = [
          stockReq.out.reason ? "reason" : "",
          stockReq.out.refund ? "refund" : "",
        ].filter(Boolean);
        setApplyStatus(
          needs.length
            ? `Add item quantities, then choose ${needs.join(" and ")}.`
            : "Add item quantities to stock out."
        );
      } else if (!floatOutReady()) {
        setApplyStatus(
          "Choose reason and refund — details apply to all ready items.",
          true
        );
      } else if (!ready.every((item) => rowHasOutDetails(item.row))) {
        setApplyStatus(
          "Stock-out details are incomplete on one or more items.",
          true
        );
      } else {
        setApplyStatus(`Ready to stock out ${ready.length} item(s).`);
      }
    } else if (!hasReady) {
      setApplyStatus("");
    }

    if (!linesEl) return;
    linesEl.innerHTML = "";
    ready.forEach((item) => {
      const complete =
        mode === "in"
          ? rowHasBuyingPrice(item.row) && rowHasSupplierDetails(item.row)
          : mode === "out"
            ? rowHasOutDetails(item.row)
            : true;
      const li = document.createElement("li");
      li.className = `stock-float-line stock-float-line--summary${
        complete ? " is-complete" : " is-incomplete"
      }${item.held ? " is-held" : ""}`;
      li.dataset.itemId = item.id;
      li.dataset.floatJump = "";
      li.setAttribute("role", "button");
      li.setAttribute("tabindex", "0");
      li.title = `Edit ${item.name}`;
      li.innerHTML = `
        <span class="stock-float-line-name"></span>
        ${item.held ? '<span class="stock-float-line-held">Held</span>' : ""}
        <span class="stock-float-line-qty"></span>
        <span class="stock-float-line-status" aria-label="${complete ? "Details complete" : "Details incomplete"}">
          <i data-lucide="${complete ? "check" : "x"}" aria-hidden="true"></i>
        </span>
        <button
          type="button"
          class="stock-float-line-remove"
          data-stock-float-remove
          data-item-id="${item.id}"
          aria-label="Remove ${String(item.name).replace(/"/g, "&quot;")}"
          title="Remove item"
        >
          <i data-lucide="x" aria-hidden="true"></i>
        </button>
      `;
      li.querySelector(".stock-float-line-name").textContent = item.name;
      li.querySelector(".stock-float-line-qty").textContent = String(item.quantity);
      linesEl.appendChild(li);
    });
    refreshIcons();
  };

  const readFloatDetails = () => {
    if (mode === "out") {
      const reason = (floatReason?.value || "").trim().toLowerCase();
      const customReason =
        reason === "custom" ? (floatCustomReason?.value || "").trim() : "";
      const refund = (floatRefund?.value || "").trim().toLowerCase();
      const refundAmount = (floatRefundAmount?.value || "").trim();
      if (floatRefund) syncRefundFromSelect(floatRefund);
      if (floatReason) syncCustomReasonFromSelect(floatReason);
      return { reason, customReason, refund, refundAmount };
    }
    const name = (floatSupplierName?.value || "").trim().toUpperCase();
    const dial = (floatSupplierDial?.value || "").trim();
    const iso = (floatRoot?.querySelector("[data-stock-float-supplier-iso]")?.value || "KE").trim();
    const phone = normalizeNationalPhone(floatSupplierPhone?.value || "", dial || "+254");
    if (floatSupplierPhone) floatSupplierPhone.value = phone;
    const payment = (floatPayment?.value || "").trim().toLowerCase();
    const supplierId = (floatSupplierId?.value || "").trim();
    return { name, dial, iso, phone, payment, supplierId };
  };

  const prepareStockInRows = () => {
    // Disable everything first so empty/closed items are not posted.
    rows().forEach((row) => setFieldsEnabled(row, false));
    rows().forEach((row) => {
      if (tracksSerial(row)) syncSerialQuantity(row);
    });
    const ready = collectReady();
    if (mode === "in") {
      const details = readFloatDetails();
      const supplierOk =
        !stockReq.in.supplier ||
        Boolean(details.name && details.dial && details.phone);
      const paymentOk = !stockReq.in.payment_status || Boolean(details.payment);
      if (supplierOk && paymentOk) {
        appliedDetails = details;
        ready.forEach((item) => writeSupplierMeta(item.row, details));
      } else if (
        details.name ||
        details.phone ||
        details.payment ||
        appliedDetails
      ) {
        const payload = paymentOk && supplierOk ? details : appliedDetails;
        if (payload) {
          ready.forEach((item) => writeSupplierMeta(item.row, payload));
        }
      }
    }
    ready.forEach((item) => {
      setRowOpen(item.row, true);
      if (tracksSerial(item.row)) syncSerialQuantity(item.row);
      setFieldsEnabled(item.row, true);
    });
    return ready;
  };

  const queueAutoStockInAndPrint = () => {
    if (!form.hasAttribute("data-supplier-print") || mode !== "in") return;
    window.clearTimeout(autoStockInTimer);
    autoStockInTimer = window.setTimeout(() => {
      submitStockInWithPrint();
    }, 280);
  };

  const confirmStaffShopAllocationIfNeeded = async () => {
    if (!requiresLoginCode || staffAllocatedToShop !== false) return true;
    const confirmed = await ensureStaffShopAllocationConfirmed({
      staffName,
      shopName: activeShopName,
      allocatedShopNames: staffAllocatedShopNames,
      action: "buy",
    });
    if (!confirmed) {
      setApplyStatus("Purchase cancelled — staff member is not allocated to this shop.");
      return false;
    }
    return true;
  };

  const submitStockInWithPrint = async () => {
    if (!form.hasAttribute("data-supplier-print") || mode !== "in") return false;
    if (autoStockInFlight || isCatalogBusy()) return false;
    if (requiresLoginCode && !loginVerified) return false;
    if (!(await confirmStaffShopAllocationIfNeeded())) return false;

    const ready = prepareStockInRows();
    if (!ready.length || !canSubmitStockIn(ready)) {
      focusFirstIncomplete(collectReady());
      renderSummary();
      return false;
    }
    if (!(await confirmHighUnitBuyingPrices(ready))) {
      renderSummary();
      return false;
    }

    autoStockInFlight = true;
    if (submitBtn) submitBtn.disabled = true;
    setApplyStatus("Recording stock and printing supplier receipt…");
    try {
      const body = new FormData(form);
      body.set("ajax", "1");
      if (highUnitBuyingLines(ready).length) {
        body.set("confirm_high_buying_price", "1");
      }
      const { response, data } = await postWithCsrfRetry(
        form.getAttribute("action") || window.location.href,
        {
          method: "POST",
          headers: { Accept: "application/json" },
          body,
        }
      );
      if (!response.ok || !data.ok) {
        setApplyStatus(data.error || "Could not stock in items.", true);
        autoStockInFlight = false;
        if (submitBtn) submitBtn.disabled = false;
        renderSummary();
        return false;
      }
      setApplyStatus(data.message || "Stocked in. Printing supplier receipt…");
      if (data.receipt_text && window.RichcomPrinter?.printReceipt) {
        await window.RichcomPrinter.printReceipt({
          text: data.receipt_text,
          channel: data.print_via || "",
          qr: data.receipt_qr || null,
          fontStyle: data.receipt_font || null,
          ticket: data.receipt_ticket || null,
          paperWidth: data.receipt_paper_width || "",
        });
      }
      try {
        const mod = await import("./offline/catalog-cache.js");
        await mod.notifyCatalogChanged?.({
          scopes: ["all"],
          reason: "stock_in",
          softReload: true,
        });
      } catch (_err) {
        /* optional */
      }
      window.location.assign(data.next || window.location.href);
      return true;
    } catch (_) {
      setApplyStatus("Network error while stocking in.", true);
      autoStockInFlight = false;
      if (submitBtn) submitBtn.disabled = false;
      renderSummary();
      return false;
    }
  };

  const applyDetailsToReady = () => {
    const ready = collectReady();
    if (!ready.length) {
      setApplyStatus("Add item quantity/serials first.", true);
      return false;
    }
    if (mode === "out") {
      if (!floatOutReady()) {
        const details = readFloatDetails();
        if (stockReq.out.reason && !details.reason) {
          setApplyStatus("Choose a stock-out reason.", true);
          floatReason?.focus();
        } else if (details.reason === "custom" && !details.customReason) {
          setApplyStatus("Enter a custom reason.", true);
          floatCustomReason?.focus();
        } else if (
          stockReq.out.refund &&
          details.refund !== "yes" &&
          details.refund !== "no"
        ) {
          setApplyStatus("Choose whether a refund applies.", true);
          floatRefund?.focus();
        } else if (stockReq.out.refund && details.refund === "yes") {
          setApplyStatus(
            "Enter a whole-number refund amount greater than zero.",
            true
          );
          floatRefundAmount?.focus();
        } else {
          setApplyStatus("Complete stock-out details first.", true);
        }
        return false;
      }
      autoApplyDetailsToReady({ silent: false });
      renderSummary();
      return true;
    }

    if (stockReq.in.supplier && !supplierCoreReady()) {
      const details = readFloatDetails();
      if (!details.phone) {
        setApplyStatus("Enter supplier phone.", true);
        floatSupplierPhone?.focus();
      } else if (!details.name) {
        setApplyStatus("Enter supplier name.", true);
        floatSupplierName?.focus();
      } else {
        setApplyStatus("Select a country.", true);
        floatRoot
          ?.querySelector(
            "[data-stock-float-phone-wrap] [data-stock-country-trigger]"
          )
          ?.focus();
      }
      return false;
    }
    if (stockReq.in.payment_status && !floatSupplierReady()) {
      setApplyStatus("Select payment status before applying.", true);
      floatPayment?.focus();
      return false;
    }
    autoApplyDetailsToReady({ silent: false });
    renderSummary();
    return true;
  };

  const clearItemMeta = (row) => {
    const inputs = getInputsRow(row);
    if (!inputs) return;
    const buying = inputs.querySelector("[data-stock-buying-price]");
    const payment = inputs.querySelector("[data-stock-payment]");
    const name = inputs.querySelector("[data-stock-supplier-name]");
    const phone = inputs.querySelector("[data-stock-supplier-phone]");
    const supplierId = inputs.querySelector("[data-stock-supplier-id]");
    const reason = inputs.querySelector("[data-stock-reason]");
    const customReason = inputs.querySelector("[data-stock-custom-reason]");
    const refund = inputs.querySelector("[data-stock-refund]");
    const refundAmount = inputs.querySelector("[data-stock-refund-amount]");
    if (buying) buying.value = "";
    if (payment) payment.value = "";
    if (name) name.value = "";
    if (phone) phone.value = "";
    if (supplierId) supplierId.value = "";
    if (reason) reason.value = mode === "out" ? "custom" : "";
    if (customReason) customReason.value = "";
    if (refund) refund.value = "";
    if (refundAmount) refundAmount.value = "";
    syncRefundAmountVisibility(inputs, "");
    syncCustomReasonVisibility(inputs, reason?.value || "");
    setCountryOnField(inputs, "+254", "KE");
  };

  const clearAll = () => {
    appliedDetails = null;
    if (floatSupplierName) floatSupplierName.value = "";
    if (floatSupplierPhone) floatSupplierPhone.value = "";
    if (floatSupplierId) floatSupplierId.value = "";
    if (floatPayment) floatPayment.value = "";
    if (floatReason) floatReason.value = mode === "out" ? "custom" : "";
    if (floatCustomReason) floatCustomReason.value = "";
    if (floatRefund) floatRefund.value = "";
    if (floatRefundAmount) floatRefundAmount.value = "";
    syncRefundAmountVisibility(floatRoot, "");
    syncCustomReasonVisibility(floatRoot, floatReason?.value || "");
    setCountryOnField(floatRoot?.querySelector("[data-stock-float-phone-wrap]"), "+254", "KE");
    setApplyStatus("");

    [...rows()].forEach((row) => {
      removeItemRow(row, { silent: true });
    });
    renderSummary();
  };

  form.addEventListener("click", (event) => {
    const itemRemoveBtn = event.target.closest("[data-stock-item-remove]");
    if (itemRemoveBtn) {
      event.preventDefault();
      event.stopPropagation();
      const row =
        itemRemoveBtn.closest("[data-item-row][data-item-id]") ||
        findItemRowFromNode(itemRemoveBtn);
      if (row) {
        removeItemRow(row);
        renderSummary();
      }
      return;
    }

    const addBtn = event.target.closest("[data-stock-serial-add]");
    if (addBtn) {
      event.preventDefault();
      event.stopPropagation();
      const row = findItemRowFromNode(addBtn);
      if (!row) return;
      if (usesInlineSerialScanned(row)) {
        commitInlineSerialEntry(row);
      } else {
        focusInlineSerialEntry(row) || addSerialRow(row);
      }
      return;
    }

    const scannedRemove = event.target.closest("[data-stock-serial-scanned-remove]");
    if (scannedRemove) {
      event.preventDefault();
      event.stopPropagation();
      const row = findItemRowFromNode(scannedRemove);
      scannedRemove.closest("li")?.remove();
      const scanned = row ? getInlineSerialScanned(row) : null;
      if (scanned && !scanned.querySelector("li")) scanned.hidden = true;
      if (row) refreshRowState(row);
      if (row) focusInlineSerialEntry(row);
      return;
    }

    const removeBtn = event.target.closest("[data-stock-serial-remove]");
    if (removeBtn) {
      event.preventDefault();
      const row = findItemRowFromNode(removeBtn);
      const serialRow = removeBtn.closest(".stock-serial-row");
      if (!row || !serialRow) return;
      const serialRows = getSerialRows(row);
      if (serialRows.length <= 1) {
        const input = serialRow.querySelector("[data-stock-serial-input]");
        if (input) input.value = "";
      } else {
        serialRow.remove();
      }
      refreshRowState(row);
      getSerialRows(row)
        .at(0)
        ?.querySelector("[data-stock-serial-input]")
        ?.focus();
      return;
    }

    const toggle = event.target.closest("[data-stock-item-toggle]");
    if (!toggle) return;
    const row = toggle.closest("[data-item-row][data-item-id]");
    const allRows = rows();
    if (!row || !allRows.includes(row)) return;

    if (simpleCatalog) {
      if (isParkedRow(row) || row.classList.contains("is-selected")) {
        // Already in Your items — focus qty/price without collapsing others.
        setRowOpen(row, true);
        row.scrollIntoView({ behavior: "smooth", block: "nearest" });
        renderSummary();
        return;
      }
      const openOthers = allRows.filter(
        (other) =>
          other !== row &&
          (other.classList.contains("is-open") || other.classList.contains("is-selected")) &&
          !isParkedRow(other)
      );
      for (const other of openOthers) {
        closeAndParkRow(other);
      }
      // Park with qty / unit buy always visible alongside other selected lines.
      parkSelectedRow(row);
      setRowOpen(row, true, { focus: false });
      if (panel.hasAttribute("data-stock-catalog-search-first")) {
        panel.dispatchEvent(new CustomEvent("stock-catalog:reset-search"));
      }
      focusItemSearch();
      row.scrollIntoView({ behavior: "smooth", block: "nearest" });
      renderSummary();
      return;
    }

    const willOpen = !row.classList.contains("is-open");

    if (willOpen) {
      const openOthers = allRows.filter(
        (other) => other !== row && other.classList.contains("is-open")
      );
      for (const other of openOthers) {
        if (!closeAndParkRow(other)) return;
      }
      setRowOpen(row, true);
      // Popup search-first: clear live search so the selected item parks cleanly.
      if (panel.hasAttribute("data-stock-catalog-search-first")) {
        const searchInput = panel.querySelector("[data-item-search]");
        if (searchInput && searchInput.value) {
          searchInput.value = "";
          searchInput.dispatchEvent(new Event("search", { bubbles: true }));
        }
      }
      row.scrollIntoView({ behavior: "smooth", block: "nearest" });
      renderSummary();
      return;
    }

    if (!closeAndParkRow(row)) return;
    renderSummary();
  });

  panel.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    const target = event.target;
    if (!(target instanceof Element)) return;
    const row = findItemRowFromNode(target);
    if (!row) return;

    if (target.matches("[data-stock-serial-entry]")) {
      event.preventDefault();
      event.stopPropagation();
      commitInlineSerialEntry(row);
      return;
    }

    if (
      simpleCatalog &&
      target.matches(
        "[data-stock-qty]:not([type='hidden']), [data-stock-buying-price]"
      )
    ) {
      event.preventDefault();
      event.stopPropagation();
      refreshRowState(row);
      if (target.matches("[data-stock-qty]:not([type='hidden'])")) {
        const price = getInputsRow(row)?.querySelector("[data-stock-buying-price]");
        if (price && !String(price.value || "").trim()) {
          price.focus();
          price.select?.();
          return;
        }
      }
      const searchInput = panel.querySelector("[data-item-search]");
      searchInput?.focus();
      return;
    }

    if (!target.matches("[data-stock-serial-input]")) return;
    event.preventDefault();
    event.stopPropagation();

    if (mode === "out") {
      const root = target.closest("[data-serial-search-root]");
      const firstOption = root?.querySelector(
        ".stock-supplier-suggest-option:not([disabled])"
      );
      if (firstOption) {
        firstOption.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
        return;
      }
    }

    refreshRowState(row);
    const currentValue = normalizeSerial(target.value);
    if (!currentValue) return;
    const hasEmpty = getSerialRows(row).some((serialRow) => {
      const input = serialRow.querySelector("[data-stock-serial-input]");
      if (input === target) return false;
      return !normalizeSerial(input?.value);
    });
    if (!hasEmpty) addSerialRow(row);
  });

  panel.addEventListener("myshop:serial-applied", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (!target.matches("[data-stock-serial-entry], [data-stock-serial-input]")) return;
    const row = findItemRowFromNode(target);
    if (!row || !tracksSerial(row)) return;

    if (target.matches("[data-stock-serial-entry]")) {
      const serial = normalizeSerial(event.detail?.serial || target.value);
      commitInlineSerialEntry(row, serial ? { serial } : {});
      return;
    }

    if (mode !== "in") return;
    const list =
      getInputsBag(row)?.querySelector("[data-stock-serial-scanned]") ||
      getInputsBag(row)?.querySelector("[data-stock-serial-list]") ||
      row.querySelector("[data-stock-serial-list]");
    queueSerialInStockCheck(target, {
      itemId: row.dataset.itemId || "",
      container: list,
      immediate: true,
    });
    refreshRowState(row);
    const hasEmpty = getSerialRows(row).some((serialRow) => {
      const value = normalizeSerial(
        serialRow.querySelector("[data-stock-serial-input]")?.value
      );
      return !value;
    });
    if (!hasEmpty) {
      window.setTimeout(() => addSerialRow(row), 40);
    }
  });

  panel.addEventListener("focusin", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    // Keep Your-items qty / unit buy visible while searching for more lines.
    if (simpleCatalog && target.matches("[data-item-search]")) {
      return;
    }
    if (mode !== "out") return;
    if (!target.matches("[data-serial-search]")) return;
    queueSerialSearch(target);
  });

  const onFieldChange = (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (
      target.matches(
        "[data-stock-float-supplier-name], [data-stock-float-supplier-phone], [data-stock-float-supplier-dial], [data-stock-float-payment], [data-stock-float-reason], [data-stock-float-custom-reason], [data-stock-float-refund], [data-stock-float-refund-amount]"
      )
    ) {
      if (target.matches("[data-stock-float-refund]")) {
        syncRefundFromSelect(target);
      }
      if (target.matches("[data-stock-float-reason]")) {
        syncCustomReasonFromSelect(target);
      }
      if (target.matches("[data-stock-float-supplier-name], [data-stock-float-supplier-phone]")) {
        if (target.matches("[data-stock-float-supplier-phone]")) {
          delete target.dataset.supplierResolved;
          normalizePhoneInput(target);
        } else {
          const start = target.selectionStart;
          const end = target.selectionEnd;
          target.value = target.value.toUpperCase();
          if (typeof start === "number" && typeof end === "number") {
            target.setSelectionRange(start, end);
          }
        }
        if (target.matches("[data-supplier-search]")) queueSupplierSearch(target);
      }
      renderSummary();
      if (loginVerified && staffAllocatedToShop !== false) queueAutoStockInAndPrint();
      return;
    }

    const itemRow = findItemRowFromNode(target);
    if (!itemRow) return;
    if (target.matches(
      "[data-stock-serial-input], [data-stock-qty], [data-stock-buying-price], [data-stock-supplier-name], [data-stock-supplier-phone], [data-stock-supplier-dial], [data-stock-payment], [data-stock-reason], [data-stock-custom-reason], [data-stock-refund], [data-stock-refund-amount]"
    )) {
      if (target.matches("[data-stock-refund]")) {
        syncRefundFromSelect(target);
      }
      if (target.matches("[data-stock-reason]")) {
        syncCustomReasonFromSelect(target);
      }
      if (target.matches("[data-stock-buying-price]")) {
        syncBuyPriceGhost(target);
      }
      if (target.matches("[data-stock-supplier-phone]")) {
        delete target.dataset.supplierResolved;
        normalizePhoneInput(target);
      } else if (target.matches("[data-stock-supplier-name]")) {
        const start = target.selectionStart;
        const end = target.selectionEnd;
        target.value = target.value.toUpperCase();
        if (typeof start === "number" && typeof end === "number") {
          target.setSelectionRange(start, end);
        }
      }
      if (target.matches("[data-supplier-search]")) queueSupplierSearch(target);
      if (
        (mode === "out" || mode === "request") &&
        target.matches("[data-serial-search], [data-stock-serial-entry]")
      ) {
        const start = target.selectionStart;
        const end = target.selectionEnd;
        target.value = target.value.toUpperCase();
        if (typeof start === "number" && typeof end === "number") {
          target.setSelectionRange(start, end);
        }
        queueSerialSearch(target);
      }
      if (mode === "in" && target.matches("[data-stock-serial-entry]")) {
        if (target.dataset.serialScanApply === "1") {
          delete target.dataset.serialScanApply;
          return;
        }
        const raw = String(target.value || "");
        if (/[\r\n]/.test(raw)) {
          target.value = raw.replace(/[\r\n]+/g, "").trim().toUpperCase();
          commitInlineSerialEntry(itemRow);
          if (loginVerified && staffAllocatedToShop !== false) queueAutoStockInAndPrint();
          return;
        }
        const start = target.selectionStart;
        const end = target.selectionEnd;
        target.value = raw.toUpperCase();
        if (typeof start === "number" && typeof end === "number") {
          target.setSelectionRange(start, end);
        }
        target.classList.remove("is-duplicate");
        const scanned =
          getInputsBag(itemRow)?.querySelector("[data-stock-serial-scanned]") ||
          itemRow.querySelector("[data-stock-serial-scanned]");
        queueSerialInStockCheck(target, {
          itemId: itemRow.dataset.itemId || "",
          container: scanned,
        });
      }
      if (mode === "in" && target.matches("[data-stock-serial-input]:not([data-stock-serial-entry])")) {
        const start = target.selectionStart;
        const end = target.selectionEnd;
        target.value = target.value.toUpperCase();
        if (typeof start === "number" && typeof end === "number") {
          target.setSelectionRange(start, end);
        }
        const list =
          getInputsBag(itemRow)?.querySelector("[data-stock-serial-list]") ||
          itemRow.querySelector("[data-stock-serial-list]");
        queueSerialInStockCheck(target, {
          itemId: itemRow.dataset.itemId || "",
          container: list,
        });
      }
      refreshRowState(itemRow);
      if (loginVerified && staffAllocatedToShop !== false) queueAutoStockInAndPrint();
      return;
    }
    syncFilled(itemRow);
    renderSummary();
  };

  panel.addEventListener("input", onFieldChange);
  panel.addEventListener("change", onFieldChange);
  floatRoot?.addEventListener("input", onFieldChange);
  floatRoot?.addEventListener("change", onFieldChange);

  // Dedicated refund toggle so amount field always appears for Yes.
  const onRefundChange = (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (!target.matches("[data-stock-refund], [data-stock-float-refund]")) return;
    syncRefundFromSelect(target);
    renderSummary();
  };
  document.addEventListener("change", onRefundChange);
  document.addEventListener("input", onRefundChange);

  // Custom reason text field appears when Reason = Custom.
  const onReasonChange = (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (!target.matches("[data-stock-reason], [data-stock-float-reason]")) return;
    syncCustomReasonFromSelect(target);
    renderSummary();
  };
  document.addEventListener("change", onReasonChange);

  if (floatRefund) syncRefundFromSelect(floatRefund);
  document.querySelectorAll("[data-stock-refund]").forEach((select) => {
    syncRefundFromSelect(select);
  });
  if (floatReason) syncCustomReasonFromSelect(floatReason);
  document.querySelectorAll("[data-stock-reason]").forEach((select) => {
    syncCustomReasonFromSelect(select);
  });

  applyBtn?.addEventListener("click", (event) => {
    event.preventDefault();
    applyDetailsToReady();
  });

  const supplierSearchUrl =
    form.dataset.supplierSearchUrl ||
    form.getAttribute("data-supplier-search-url") ||
    "";
  let supplierSearchTimer = null;
  let supplierSearchSeq = 0;
  let fillingSupplier = false;

  const hideSupplierSuggest = (root) => {
    const nodes = root
      ? root.querySelectorAll("[data-supplier-suggest]")
      : document.querySelectorAll("[data-supplier-suggest]");
    nodes.forEach((el) => {
      el.hidden = true;
      el.classList.remove("is-open-up");
      el.innerHTML = "";
    });
  };

  const positionSupplierSuggest = (input, suggest) => {
    if (!input || !suggest) return;
    const root = input.closest("[data-supplier-search-root]");
    const host =
      root?.closest(".buy-stock-simple-confirm-card") ||
      root?.closest(".buy-stock-simple-supplier") ||
      root?.closest("[data-stock-float]") ||
      null;
    suggest.classList.remove("is-open-up");
    if (!host) return;
    const inputRect = input.getBoundingClientRect();
    const hostRect = host.getBoundingClientRect();
    const spaceBelow = hostRect.bottom - inputRect.bottom;
    // Prefer opening upward in the compact confirm footer so the match
    // does not cover Payment / Staff ID.
    if (
      spaceBelow < 180 ||
      input.matches("[data-stock-float-supplier-name], [data-stock-supplier-name]")
    ) {
      suggest.classList.add("is-open-up");
    }
  };

  const resolveSupplierTargets = (fromInput) => {
    const floatField = fromInput.closest("[data-stock-float-apply]");
    if (floatField) {
      return {
        scope: floatRoot,
        nameInput: floatSupplierName,
        phoneInput: floatSupplierPhone,
        dialRoot: floatRoot?.querySelector("[data-stock-float-phone-wrap]"),
        dialInput: floatSupplierDial,
      };
    }
    const inputs = getInputsRow(findItemRowFromNode(fromInput));
    if (!inputs) return null;
    return {
      scope: inputs,
      nameInput: inputs.querySelector("[data-stock-supplier-name]"),
      phoneInput: inputs.querySelector("[data-stock-supplier-phone]"),
      dialRoot: inputs,
      dialInput: inputs.querySelector("[data-stock-supplier-dial]"),
    };
  };

  const applySupplierResult = (fromInput, supplier, { fillAll = false, sourceBy = "" } = {}) => {
    const targets = resolveSupplierTargets(fromInput);
    if (!targets || !supplier) return;
    fillingSupplier = true;
    const supplierId = supplier.id != null ? String(supplier.id) : "";

    // Always fill both name and phone (and dial) so the other input is autofilled.
    if (targets.nameInput) {
      targets.nameInput.value = String(supplier.name || "").toUpperCase();
    }
    setCountryOnField(targets.dialRoot, supplier.dial || "+254", supplier.iso || "KE");
    if (targets.phoneInput) {
      targets.phoneInput.value = normalizeNationalPhone(
        supplier.phone || "",
        supplier.dial || "+254"
      );
      targets.phoneInput.dataset.supplierResolved = "1";
    }

    if (targets.scope === floatRoot || fromInput.closest("[data-stock-float-apply]")) {
      if (floatSupplierId) floatSupplierId.value = supplierId;
      if (floatSupplierName && targets.nameInput !== floatSupplierName) {
        floatSupplierName.value = String(supplier.name || "").toUpperCase();
      }
      if (floatSupplierPhone && targets.phoneInput !== floatSupplierPhone) {
        floatSupplierPhone.value = normalizeNationalPhone(
          supplier.phone || "",
          supplier.dial || "+254"
        );
        floatSupplierPhone.dataset.supplierResolved = "1";
      }
    } else {
      const idInput = targets.scope?.querySelector("[data-stock-supplier-id]");
      if (idInput) idInput.value = supplierId;
      if (floatSupplierId) floatSupplierId.value = supplierId;
      if (floatSupplierName) {
        floatSupplierName.value = String(supplier.name || "").toUpperCase();
      }
      if (floatSupplierPhone) {
        floatSupplierPhone.value = normalizeNationalPhone(
          supplier.phone || "",
          supplier.dial || "+254"
        );
        floatSupplierPhone.dataset.supplierResolved = "1";
      }
      if (floatRoot) {
        setCountryOnField(
          floatRoot.querySelector("[data-stock-float-phone-wrap]") || floatRoot,
          supplier.dial || "+254",
          supplier.iso || "KE"
        );
      }
    }

    fillingSupplier = false;
    hideSupplierSuggest(targets.scope);
    hideSupplierSuggest(floatRoot);
    const itemRow = findItemRowFromNode(fromInput);
    if (itemRow) refreshRowState(itemRow);
    autoApplyDetailsToReady({ silent: false });
    renderSummary();
  };

  const renderSupplierSuggest = (input, results) => {
    const root = input.closest("[data-supplier-search-root]");
    const suggest = root?.querySelector("[data-supplier-suggest]");
    if (!suggest) return;
    suggest.innerHTML = "";
    const by = input.getAttribute("data-supplier-search") || "name";
    const query = String(input.value || "").trim().toUpperCase();

    // Already filled with the only match — don't float the name over Payment.
    if (
      by === "name" &&
      results.length === 1 &&
      String(results[0]?.name || "").trim().toUpperCase() === query
    ) {
      suggest.hidden = true;
      return;
    }

    if (!results.length) {
      const empty = document.createElement("button");
      empty.type = "button";
      empty.className = "stock-supplier-suggest-option is-empty";
      empty.disabled = true;
      empty.innerHTML =
        `<strong>No registered supplier</strong><small>Keep typing or enter a new supplier</small>`;
      suggest.appendChild(empty);
      positionSupplierSuggest(input, suggest);
      suggest.hidden = false;
      return;
    }
    results.forEach((supplier) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "stock-supplier-suggest-option";
      btn.innerHTML = `<strong></strong><small></small>`;
      const phoneLabel = `${supplier.dial || ""}${supplier.phone || ""}`;
      if (by === "name") {
        btn.querySelector("strong").textContent = supplier.name || "";
        btn.querySelector("small").textContent = phoneLabel;
      } else {
        btn.querySelector("strong").textContent = phoneLabel;
        btn.querySelector("small").textContent = supplier.name || "";
      }
      btn.addEventListener("mousedown", (event) => {
        event.preventDefault();
        applySupplierResult(input, supplier, { fillAll: true });
      });
      suggest.appendChild(btn);
    });
    positionSupplierSuggest(input, suggest);
    suggest.hidden = false;
  };

  const runSupplierSearch = async (input) => {
    if (!supplierSearchUrl || fillingSupplier || mode !== "in") return;
    const by = input.getAttribute("data-supplier-search");
    if (!by) return;
    const query = (input.value || "").trim();
    const root = input.closest("[data-supplier-search-root]");
    const minLen = by === "phone" ? 3 : 2;
    if (query.length < minLen) {
      hideSupplierSuggest(root);
      return;
    }

    const dial =
      root?.querySelector("[data-stock-float-supplier-dial], [data-stock-supplier-dial]")?.value ||
      floatSupplierDial?.value ||
      "";
    const seq = ++supplierSearchSeq;
    const params = new URLSearchParams({ q: query, by });
    if (by === "phone" && dial) params.set("dial", dial);

    try {
      const response = await fetch(`${supplierSearchUrl}?${params.toString()}`, {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      if (!response.ok) return;
      const data = await response.json();
      if (seq !== supplierSearchSeq) return;
      if (!data || data.ok === false) return;
      const results = Array.isArray(data.results) ? data.results : [];
      renderSupplierSuggest(input, results);

      // Phone → autofill name. Name → suggest only; user must pick a row.
      if (by !== "phone" || !results.length) return;
      const digits = (value) => String(value || "").replace(/\D+/g, "");
      const qDigits = digits(query);
      if (qDigits.length < 7) return;
      const match =
        results.find((row) => digits(row.phone) === qDigits) ||
        (results.length === 1 && digits(results[0].phone).includes(qDigits)
          ? results[0]
          : null);
      if (match) applySupplierResult(input, match, { fillAll: true });
    } catch (_error) {
      /* ignore network errors during typing */
    }
  };

  const queueSupplierSearch = (input) => {
    if (!(input instanceof Element)) return;
    window.clearTimeout(supplierSearchTimer);
    supplierSearchTimer = window.setTimeout(() => runSupplierSearch(input), 180);
  };

  floatRoot?.addEventListener("focusin", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (
      target.matches(
        "[data-stock-float-payment], [data-stock-float-reason], [data-stock-float-custom-reason], [data-stock-float-refund], [data-stock-login-code], [data-stock-float-login-code]"
      )
    ) {
      hideSupplierSuggest(floatRoot);
      return;
    }
    if (!target.matches("[data-supplier-search]")) return;
    if ((target.value || "").trim()) queueSupplierSearch(target);
  });

  floatRoot?.addEventListener("focusout", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (!target.matches("[data-supplier-search]")) return;
    const next = event.relatedTarget;
    if (next instanceof Element && next.closest("[data-supplier-search-root]")) return;
    window.setTimeout(() => {
      const active = document.activeElement;
      if (
        active instanceof Element &&
        active.closest("[data-supplier-search-root]")
      ) {
        return;
      }
      hideSupplierSuggest(floatRoot);
    }, 0);
  });

  // Form-level backup so float fields always search even if a parent listener misses.
  form.addEventListener("input", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (!target.matches("[data-supplier-search]")) return;
    if (target.matches("[data-stock-float-supplier-phone]")) {
      delete target.dataset.supplierResolved;
      normalizePhoneInput(target);
    } else if (target.matches("[data-stock-float-supplier-name], [data-stock-supplier-name]")) {
      const start = target.selectionStart;
      const end = target.selectionEnd;
      target.value = String(target.value || "").toUpperCase();
      if (typeof start === "number" && typeof end === "number") {
        target.setSelectionRange(start, end);
      }
    }
    queueSupplierSearch(target);
  });

  const serialSearchUrl = form.dataset.serialSearchUrl || "";
  let serialSearchTimer = null;
  let serialSearchSeq = 0;

  const hideSerialSuggest = (root) => {
    const nodes = root
      ? root.querySelectorAll("[data-serial-suggest]")
      : document.querySelectorAll("[data-serial-suggest]");
    nodes.forEach((el) => {
      el.hidden = true;
      el.innerHTML = "";
    });
  };

  const otherSelectedSerials = (row, exceptInput) => {
    const selected = collectSerials(row);
    const pending = normalizeSerial(exceptInput?.value);
    if (pending) {
      return selected.filter((serial) => serial !== pending);
    }
    return selected;
  };

  const renderSerialSuggest = (input, results) => {
    const root = input.closest("[data-serial-search-root]");
    const suggest = root?.querySelector("[data-serial-suggest]");
    if (!suggest) return;
    suggest.innerHTML = "";
    if (!results.length) {
      const empty = document.createElement("button");
      empty.type = "button";
      empty.className = "stock-supplier-suggest-option";
      empty.disabled = true;
      empty.innerHTML = `<strong>No matching serials</strong><small>Available at this shop only</small>`;
      suggest.appendChild(empty);
      suggest.hidden = false;
      return;
    }
    results.forEach((serial) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "stock-supplier-suggest-option";
      btn.innerHTML = `<strong></strong>`;
      btn.querySelector("strong").textContent = serial;
      btn.addEventListener("mousedown", (event) => {
        event.preventDefault();
        hideSerialSuggest(root);
        const row = findItemRowFromNode(input);
        if (!row) return;
        if (input.matches("[data-stock-serial-entry]")) {
          input.value = serial;
          commitInlineSerialEntry(row, { serial });
          return;
        }
        input.value = serial;
        refreshRowState(row);
        addSerialRow(row);
      });
      suggest.appendChild(btn);
    });
    suggest.hidden = false;
  };

  const runSerialSearch = async (input) => {
    if (mode !== "out" || !serialSearchUrl) return;
    const row = findItemRowFromNode(input);
    if (!row || !tracksSerial(row)) return;
    const itemId = row.dataset.itemId || "";
    const shopId = form.querySelector("[data-stock-shop]")?.value || "";
    if (!itemId || !shopId) return;

    const root = input.closest("[data-serial-search-root]");
    const query = normalizeSerial(input.value);
    const seq = ++serialSearchSeq;
    const params = new URLSearchParams({
      item_id: itemId,
      shop_id: shopId,
      q: query,
    });
    otherSelectedSerials(row, input).forEach((serial) => params.append("exclude", serial));

    try {
      const response = await fetch(`${serialSearchUrl}?${params.toString()}`, {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      if (!response.ok) return;
      const data = await response.json();
      if (seq !== serialSearchSeq) return;
      const results = Array.isArray(data.results) ? data.results : [];
      renderSerialSuggest(input, results);
      if (results.length === 1 && query && results[0] === query) {
        hideSerialSuggest(root);
      }
    } catch (_error) {
      /* ignore network errors during typing */
    }
  };

  const queueSerialSearch = (input) => {
    window.clearTimeout(serialSearchTimer);
    serialSearchTimer = window.setTimeout(() => runSerialSearch(input), 220);
  };

  const syncAllRows = () => {
    rows().forEach((row) => {
      if (simpleCatalog && (isParkedRow(row) || row.classList.contains("is-selected"))) {
        // Your items always show qty / unit buy, even with many lines.
        setRowOpen(row, true, { focus: false });
        syncFilled(row);
        return;
      }
      setRowOpen(row, false);
      syncFilled(row);
    });
  };
  syncAllRows();
  // Live search re-renders every keystroke; keep the summary off that frame.
  let summaryFrame = 0;
  const queueSummary = () => {
    if (summaryFrame) return;
    summaryFrame = window.requestAnimationFrame(() => {
      summaryFrame = 0;
      renderSummary();
    });
  };

  document.addEventListener("stock-catalog:rendered", () => {
    // Keep parked/open state; only close brand-new unloaded rows.
    // Live search re-fires this — never steal focus from the search box.
    rows().forEach((row) => {
      if (simpleCatalog && (isParkedRow(row) || row.classList.contains("is-selected"))) {
        syncItemRemoveControls(row);
      }
      // Rows are reused across renders, so each only needs one sync pass.
      // parkSelectedRow / removeItemRow clear the marker when state changes.
      if (row.dataset.stockRowSynced === "1") return;
      row.dataset.stockRowSynced = "1";
      const reason = getInputsRow(row)?.querySelector("[data-stock-reason]");
      if (reason) syncCustomReasonFromSelect(reason);
      if (
        row.classList.contains("is-open") ||
        row.classList.contains("is-filled") ||
        row.classList.contains("is-selected") ||
        (simpleCatalog && isParkedRow(row))
      ) {
        if (simpleCatalog && (isParkedRow(row) || row.classList.contains("is-selected"))) {
          setRowOpen(row, true, { focus: false });
          syncItemRemoveControls(row);
        }
        return;
      }
      setRowOpen(row, false);
      syncFilled(row);
    });
    queueSummary();
  });

  document.addEventListener("stock-catalog:busy", (event) => {
    catalogBusy = Boolean(event.detail?.busy);
    renderSummary();
  });

  clearBtn?.addEventListener("click", clearAll);

  const jumpToFloatLine = (jumpLi) => {
    const itemId = jumpLi.getAttribute("data-item-id");
    const row = rows().find((r) => r.getAttribute("data-item-id") === itemId);
    if (!row) return;
    setRowOpen(row, true);
    const inputs = getInputsRow(row);
    flashStockTarget(row);
    revealAndFocus(
      inputs?.querySelector("[data-stock-qty]:not([type='hidden'])") ||
        inputs?.querySelector("[data-stock-serial-input]") ||
        inputs?.querySelector("[data-stock-buying-price]") ||
        row
    );
  };

  floatRoot?.addEventListener("click", (event) => {
    const removeBtn = event.target.closest("[data-stock-float-remove]");
    if (removeBtn) {
      event.preventDefault();
      const itemId = removeBtn.getAttribute("data-item-id");
      if (!itemId) return;
      const row = rows().find((r) => r.getAttribute("data-item-id") === itemId);
      if (!row) return;
      removeItemRow(row);
      renderSummary();
      return;
    }
    // Click a ready line to jump to that item's inputs.
    const jumpLi = event.target.closest("[data-float-jump]");
    if (!jumpLi || !linesEl?.contains(jumpLi)) return;
    event.preventDefault();
    jumpToFloatLine(jumpLi);
  });

  floatRoot?.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const jumpLi = event.target.closest?.("[data-float-jump]");
    if (!jumpLi || !linesEl?.contains(jumpLi)) return;
    event.preventDefault();
    jumpLi.click();
  });

  loginCodeInput?.addEventListener("input", () => {
    loginVerified = false;
    staffAllocatedToShop = null;
    staffName = "";
    staffAllocatedShopNames = [];
    renderSummary();
    window.clearTimeout(loginVerifyTimer);
    loginVerifyTimer = window.setTimeout(async () => {
      const ok = await verifyLoginCode();
      if (ok && staffAllocatedToShop !== false) queueAutoStockInAndPrint();
    }, 220);
  });
  loginCodeInput?.addEventListener("blur", async () => {
    const ok = await verifyLoginCode();
    if (ok && staffAllocatedToShop !== false) queueAutoStockInAndPrint();
  });

  form.addEventListener("submit", async (event) => {
    // Shelf panel buttons post natively as shelf_action — not a bulk submit.
    if (event.submitter && event.submitter.name === "shelf_action") return;
    if (isCatalogBusy()) {
      event.preventDefault();
      blockSubmit(
        "Wait — items are still loading. Try again in a moment.",
        submitBtn || floatRoot
      );
      return;
    }

    const shopSelect = form.querySelector("[data-stock-shop]");
    const fromSelect = form.querySelector("[data-stock-from-shop]");
    const printSupplier = form.hasAttribute("data-supplier-print") && mode === "in";

    if (shopSelect && !shopSelect.value) {
      event.preventDefault();
      shopSelect.focus();
      return;
    }

    if (mode === "request") {
      if (fromSelect && !fromSelect.value) {
        event.preventDefault();
        fromSelect.focus();
        return;
      }
      if (shopSelect && fromSelect && shopSelect.value === fromSelect.value) {
        event.preventDefault();
        fromSelect.focus();
        return;
      }
    }

    rows().forEach((row) => {
      if (tracksSerial(row)) syncSerialQuantity(row);
    });

    const ready = collectReady();
    if (focusFirstIncomplete(ready)) {
      event.preventDefault();
      return;
    }
    if (requiresLoginCode && !loginVerified) {
      event.preventDefault();
      const ok = await verifyLoginCode();
      if (!ok) {
        blockSubmit("Enter staff ID first — 6-digit verification below.", loginCodeInput);
        return;
      }
    }
    if (!(await confirmStaffShopAllocationIfNeeded())) {
      event.preventDefault();
      return;
    }

    if (printSupplier) {
      event.preventDefault();
      await submitStockInWithPrint();
      return;
    }

    event.preventDefault();
    rows().forEach((row) => {
      const active = getQty(row) > 0;
      if (active) {
        setRowOpen(row, true);
        syncSerialQuantity(row);
      }
      setFieldsEnabled(row, active);
    });

    // Mirror print path: only post ready lines, with serials synced.
    rows().forEach((row) => setFieldsEnabled(row, false));
    const readyActive = collectReady();
    readyActive.forEach((item) => {
      setRowOpen(item.row, true);
      if (tracksSerial(item.row)) syncSerialQuantity(item.row);
      setFieldsEnabled(item.row, true);
    });
    if (mode === "request") {
      const noteValue = (floatNote?.value || "").trim();
      readyActive.forEach((item) => {
        const noteField = getInputsRow(item.row)?.querySelector("[data-stock-note]");
        if (noteField) noteField.value = noteValue;
      });
    }

    if (!(await confirmHighUnitBuyingPrices(readyActive))) {
      renderSummary();
      return;
    }

    if (autoStockInFlight) return;
    autoStockInFlight = true;
    if (submitBtn) submitBtn.disabled = true;
    setApplyStatus(
      mode === "out" ? "Submitting stock out…" : "Submitting stock in…"
    );
    try {
      const body = new FormData(form);
      body.set("ajax", "1");
      if (highUnitBuyingLines(readyActive).length) {
        body.set("confirm_high_buying_price", "1");
      }
      const { response, data } = await postWithCsrfRetry(
        form.getAttribute("action") || window.location.href,
        {
          method: "POST",
          headers: {
            Accept: "application/json",
            "X-Requested-With": "XMLHttpRequest",
          },
          body,
        }
      );
      if (!response.ok || !data.ok) {
        const errors = Array.isArray(data.errors) ? data.errors.filter(Boolean) : [];
        setApplyStatus(
          data.error ||
            errors[0] ||
            "Could not submit. Your entries were kept — try again.",
          true
        );
        autoStockInFlight = false;
        renderSummary();
        return;
      }
      setApplyStatus(data.message || "Submitted successfully.");
      if (data.receipt_text && window.RichcomPrinter?.printReceipt) {
        try {
          await window.RichcomPrinter.printReceipt({
            text: data.receipt_text,
            channel: data.print_via || "",
            qr: data.receipt_qr || null,
            fontStyle: data.receipt_font || null,
            ticket: data.receipt_ticket || null,
            paperWidth: data.receipt_paper_width || "",
          });
        } catch (_printErr) {
          /* printing is best-effort; the movement already saved */
        }
      }
      import("./offline/catalog-cache.js")
        .then((mod) =>
          mod.notifyCatalogChanged?.({
            scopes: ["all"],
            reason: "stock_submit",
            softReload: true,
          })
        )
        .catch(() => {})
        .finally(() => {
          window.location.assign(data.next || window.location.href);
        });
      return;
    } catch (_error) {
      setApplyStatus("Network error. Your entries were kept — try again.", true);
      autoStockInFlight = false;
      renderSummary();
    }
  });

  if (window.initUppercaseInputs) window.initUppercaseInputs(floatRoot || document);

  // Shared flag country picker (compact, one menu for all rows).
  const countryMenu =
    form.querySelector("[data-stock-country-menu]") ||
    form.parentElement?.querySelector?.("[data-stock-country-menu]") ||
    document.querySelector("[data-stock-country-menu]");
  const countrySearch = countryMenu?.querySelector("[data-stock-country-search]");
  const countryOptions = [...(countryMenu?.querySelectorAll(".stock-country-option") || [])];
  let activePhoneField = null;

  const closeCountryMenu = () => {
    if (!countryMenu) return;
    countryMenu.hidden = true;
    document
      .querySelectorAll("[data-stock-country-trigger][aria-expanded='true']")
      .forEach((btn) => btn.setAttribute("aria-expanded", "false"));
    activePhoneField = null;
    if (countrySearch) countrySearch.value = "";
    countryOptions.forEach((option) => {
      if (option.parentElement) option.parentElement.hidden = false;
    });
  };

  const openCountryMenu = (trigger) => {
    if (!countryMenu || !trigger || trigger.disabled) return;
    const phoneField = trigger.closest("[data-stock-phone-field]");
    if (!phoneField) return;

    activePhoneField = phoneField;
    const rect = trigger.getBoundingClientRect();
    const menuWidth = Math.min(264, window.innerWidth - 24);
    let left = rect.left;
    if (left + menuWidth > window.innerWidth - 12) {
      left = Math.max(12, window.innerWidth - menuWidth - 12);
    }
    let top = rect.bottom + 6;
    countryMenu.hidden = false;
    const menuHeight = countryMenu.offsetHeight || 240;
    if (top + menuHeight > window.innerHeight - 12) {
      top = Math.max(12, rect.top - menuHeight - 6);
    }
    countryMenu.style.left = `${left}px`;
    countryMenu.style.top = `${top}px`;

    document
      .querySelectorAll("[data-stock-country-trigger]")
      .forEach((btn) => btn.setAttribute("aria-expanded", "false"));
    trigger.setAttribute("aria-expanded", "true");

    const currentDial =
      phoneField.querySelector("[data-stock-supplier-dial], [data-stock-float-supplier-dial]")
        ?.value || "";
    countryOptions.forEach((option) => {
      option.classList.toggle("is-selected", option.dataset.dial === currentDial);
    });
    refreshIcons();
    countrySearch?.focus();
  };

  document.addEventListener("click", (event) => {
    const trigger = event.target.closest("[data-stock-country-trigger]");
    if (trigger) {
      // Only handle triggers that belong to this stock form / float.
      if (!form.contains(trigger) && !(floatRoot && floatRoot.contains(trigger))) {
        return;
      }
      event.preventDefault();
      if (trigger.getAttribute("aria-expanded") === "true") {
        closeCountryMenu();
      } else {
        openCountryMenu(trigger);
      }
      return;
    }

    const option = event.target.closest(".stock-country-option");
    if (option && countryMenu && !countryMenu.hidden && countryMenu.contains(option)) {
      event.preventDefault();
      const { dial, iso } = option.dataset;
      if (activePhoneField && dial && iso) {
        setCountryOnField(activePhoneField, dial, iso);
        const itemRow = findItemRowFromNode(activePhoneField);
        if (itemRow) refreshRowState(itemRow);
      }
      closeCountryMenu();
      return;
    }

    if (
      countryMenu &&
      !countryMenu.hidden &&
      !countryMenu.contains(event.target)
    ) {
      closeCountryMenu();
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      closeCountryMenu();
      hideSupplierSuggest();
      hideSerialSuggest();
    }
  });

  document.addEventListener("mousedown", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (target.closest("[data-supplier-search-root]")) return;
    if (target.closest("[data-serial-search-root]")) return;
    hideSupplierSuggest();
    hideSerialSuggest();
  });

  countrySearch?.addEventListener("input", () => {
    const q = countrySearch.value.trim().toLowerCase();
    countryOptions.forEach((option) => {
      const hay = `${option.dataset.name} ${option.dataset.dial} ${option.dataset.iso}`.toLowerCase();
      if (option.parentElement) {
        option.parentElement.hidden = Boolean(q) && !hay.includes(q);
      }
    });
  });

  window.addEventListener("scroll", () => {
    if (countryMenu && !countryMenu.hidden) closeCountryMenu();
  }, true);

  const buyStockModal = form.closest('[data-modal="buy-stock"]');
  if (buyStockModal) {
    buyStockModal.addEventListener("buy-stock-modal:close", () => {
      clearAll();
      const searchInput = panel.querySelector("[data-item-search]");
      if (searchInput) searchInput.value = "";
      closeCountryMenu();
      hideSupplierSuggest();
      hideSerialSuggest();
    });
  }

  renderSummary();
})();
