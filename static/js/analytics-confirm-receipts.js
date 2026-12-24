(() => {
  const root = document.querySelector("[data-ax-confirm-receipts]");
  if (!root) return;

  const detailUrlTemplate = root.getAttribute("data-receipt-detail-url") || "";
  const confirmUrlTemplate = root.getAttribute("data-receipt-confirm-url") || "";
  const cancelUrlTemplate = root.getAttribute("data-receipt-cancel-url") || "";
  const setStatusUrlTemplate =
    root.getAttribute("data-receipt-set-status-url") || "";
  const rowsUrl = root.getAttribute("data-receipt-rows-url") || "";
  const asyncRows = root.getAttribute("data-async-rows") === "1";
  // Embedded hosts (day-session till edit): reload the whole page after
  // each successful change instead of only refreshing the row list, so
  // surrounding figures (day report) stay in sync.
  const reloadOnChange = root.getAttribute("data-reload-on-change") === "1";
  // Direct confirm (Settings → Receipts → Confirm): the selected-rows
  // "Set confirmed" action and barcode scans confirm in place — no staff
  // code (the viewing profile's permission carries it). Plain row clicks
  // always open the review popup; confirming takes the row checkbox +
  // the icon's confirm button, or the modal's own confirm flow.
  const directConfirm = root.getAttribute("data-ax-direct-confirm") === "1";

  const card = root.querySelector("[data-ax-confirm-card]");
  const liveSearch = card?.querySelector("[data-ax-confirm-live-search]");
  // Keep the cart outside transformed workspace ancestors so fixed = viewport.
  const selectBar = document.querySelector("[data-ax-confirm-select-bar]");
  const selectCount = selectBar?.querySelector("[data-ax-confirm-select-count]");
  const selectBadge = selectBar?.querySelector("[data-ax-confirm-select-badge]");
  const cartToggle = selectBar?.querySelector("[data-ax-confirm-cart-toggle]");
  const cartPanel = selectBar?.querySelector("[data-ax-confirm-cart-panel]");
  const cartClose = selectBar?.querySelector("[data-ax-confirm-cart-close]");
  const selectAll = card?.querySelector("[data-ax-confirm-select-all]");
  const clearSelectedBtn = selectBar?.querySelector("[data-ax-confirm-clear-selected]");
  const confirmSelectedBtn = selectBar?.querySelector(
    "[data-ax-confirm-confirm-selected]"
  );
  const cancelSelectedBtn = selectBar?.querySelector(
    "[data-ax-confirm-cancel-selected]"
  );
  const pendingSelectedBtn = selectBar?.querySelector(
    "[data-ax-confirm-pending-selected]"
  );
  const table = card?.querySelector("[data-ax-confirm-table]");
  const tbody = card?.querySelector("[data-ax-confirm-rows]");
  const loadingEl = card?.querySelector("[data-ax-confirm-loading]");
  const emptyEl = card?.querySelector("[data-ax-confirm-empty]");
  const noResults = card?.querySelector("[data-ax-confirm-no-results]");
  const errorEl = card?.querySelector("[data-ax-confirm-error]");
  const footnote = root.querySelector("[data-ax-confirm-footnote]");
  const periodEl = root.querySelector("[data-ax-confirm-period]");
  const filtersForm = root.querySelector("[data-analytics-filters]");
  const verifyUrl = root.getAttribute("data-verify-login-url") || "";

  const modal = document.querySelector("[data-confirm-receipt-modal]");
  const modalBody = modal?.querySelector("[data-confirm-receipt-modal-body]");
  const modalTitle = modal?.querySelector("[data-confirm-receipt-modal-title]");
  const modalActions = modal?.querySelector("[data-confirm-receipt-modal-actions]");
  const startConfirmBtn = modal?.querySelector("[data-confirm-receipt-start]");
  const setPendingBtn = modal?.querySelector("[data-confirm-receipt-set-pending]");
  const setCancelledBtn = modal?.querySelector(
    "[data-confirm-receipt-set-cancelled]"
  );
  const cancelConfirmBtn = modal?.querySelector(
    "[data-confirm-receipt-cancel-mode]"
  );
  const submitConfirmBtn = modal?.querySelector(
    "[data-confirm-receipt-submit]"
  );
  const uncheckBtn = modal?.querySelector("[data-confirm-receipt-uncheck]");
  const uncheckUrlTemplate =
    root.getAttribute("data-receipt-uncheck-url") || "";

  let detailSeq = 0;
  let rowsSeq = 0;
  let currentDetail = null;
  let currentShopId = null;
  let autoConfirmOnLoad = false;
  let confirmMode = false;
  let uncheckMode = false;
  let confirmVerified = false;
  let verifyTimer = null;
  let verifySeq = 0;
  let busy = false;
  let searchTimer = 0;
  let countLabel = "receipt";
  const CART_POS_KEY = "ax-confirm-cart-pos";
  const CART_DRAG_THRESHOLD = 8;
  let cartDrag = null;
  let cartMoved = false;

  // Mount on body so position:fixed tracks the viewport, not the receipt list.
  if (selectBar && selectBar.parentElement !== document.body) {
    document.body.appendChild(selectBar);
  }

  const getCsrf = () =>
    root.querySelector("[name=csrfmiddlewaretoken]")?.value ||
    document.querySelector("[name=csrfmiddlewaretoken]")?.value ||
    document.cookie
      .split("; ")
      .find((row) => row.startsWith("csrftoken="))
      ?.split("=")[1] ||
    "";

  const escapeHtml = (value) =>
    String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const todayIso = () => {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  };

  const splitLocalDateTime = (value) => {
    const raw = String(value || "").trim();
    if (!raw.includes("T")) {
      return { date: raw.slice(0, 10) || "", time: "" };
    }
    const [datePart, timePart = ""] = raw.split("T");
    return {
      date: (datePart || "").slice(0, 10),
      time: (timePart || "").slice(0, 5),
    };
  };

  const nowTimeHM = () => {
    const d = new Date();
    return `${String(d.getHours()).padStart(2, "0")}:${String(
      d.getMinutes()
    ).padStart(2, "0")}`;
  };

  // Payment moment defaults to now — both date and time prefilled.
  const defaultConfirmPaymentParts = (receipt = {}) => {
    const saved = splitLocalDateTime(receipt.confirmed_payment_at_local);
    if (saved.date && saved.time) return saved;
    return {
      date: saved.date || todayIso(),
      time: saved.time || nowTimeHM(),
    };
  };

  const money = (value) => {
    const n = Number(value);
    if (!Number.isFinite(n)) return String(value ?? "0");
    return Math.round(n).toLocaleString(undefined, {
      maximumFractionDigits: 0,
    });
  };

  const refreshIcons = () => {
    if (typeof window.lucide?.createIcons === "function") {
      window.lucide.createIcons();
    }
  };

  const urlFor = (template, shopId, receiptId) => {
    let seen = 0;
    return String(template || "").replace(/\/0(?=\/|$)/g, () => {
      seen += 1;
      if (seen === 1) return `/${shopId}`;
      if (seen === 2) return `/${receiptId}`;
      return "/0";
    });
  };

  const statusClass = (status) => {
    if (status === "cancelled") return "is-cancelled";
    if (status === "partial_return" || status === "partial_confirmation") {
      return "is-partial";
    }
    if (status === "confirmed") return "is-confirmed";
    return "is-pending";
  };

  const pluralize = (count, label) =>
    `${count} ${label}${count === 1 ? "" : "s"}`;

  const allRows = () =>
    [...(tbody?.querySelectorAll(".ax-receipt-row[data-receipt-id]") || [])];

  const rowCheckbox = (row) => row.querySelector("[data-ax-confirm-select-row]");

  const isActionable = (row) =>
    row.getAttribute("data-can-confirm") === "1" ||
    row.getAttribute("data-can-cancel") === "1" ||
    row.getAttribute("data-can-set-pending") === "1";

  const selectedRows = () =>
    allRows().filter((row) => Boolean(rowCheckbox(row)?.checked));

  const setListState = ({ loading = false, error = false, empty = false } = {}) => {
    if (loadingEl) loadingEl.hidden = !loading;
    if (errorEl) errorEl.hidden = !error;
    if (emptyEl) emptyEl.hidden = !empty;
    if (noResults) noResults.hidden = true;
    if (table) table.hidden = loading || error || empty;
  };

  const setCartOpen = (open) => {
    const isOpen = Boolean(open) && selectedRows().length > 0;
    if (selectBar) selectBar.classList.toggle("is-open", isOpen);
    if (cartPanel) cartPanel.hidden = !isOpen;
    if (cartToggle) {
      cartToggle.setAttribute("aria-expanded", isOpen ? "true" : "false");
      cartToggle.classList.toggle("is-open", isOpen);
    }
  };

  const clampCartPosition = (left, top) => {
    if (!selectBar) return { left, top };
    const margin = 8;
    const width = selectBar.offsetWidth || 56;
    const height = selectBar.offsetHeight || 56;
    const maxLeft = Math.max(margin, window.innerWidth - width - margin);
    const maxTop = Math.max(margin, window.innerHeight - height - margin);
    return {
      left: Math.min(Math.max(margin, left), maxLeft),
      top: Math.min(Math.max(margin, top), maxTop),
    };
  };

  const applyCartPosition = (left, top, { persist = false } = {}) => {
    if (!selectBar) return;
    const next = clampCartPosition(left, top);
    selectBar.style.setProperty("--ax-confirm-cart-x", `${next.left}px`);
    selectBar.style.setProperty("--ax-confirm-cart-y", `${next.top}px`);
    selectBar.classList.add("is-anchored");
    selectBar.classList.toggle(
      "is-left",
      next.left + selectBar.offsetWidth / 2 < window.innerWidth / 2
    );
    if (persist) {
      try {
        window.localStorage.setItem(
          CART_POS_KEY,
          JSON.stringify({ left: next.left, top: next.top })
        );
      } catch (_err) {
        /* ignore quota / private mode */
      }
    }
  };

  const restoreCartPosition = () => {
    if (!selectBar) return;
    try {
      const raw = window.localStorage.getItem(CART_POS_KEY);
      if (!raw) return;
      const saved = JSON.parse(raw);
      if (
        typeof saved?.left !== "number" ||
        typeof saved?.top !== "number" ||
        !Number.isFinite(saved.left) ||
        !Number.isFinite(saved.top)
      ) {
        return;
      }
      applyCartPosition(saved.left, saved.top);
    } catch (_err) {
      /* ignore bad storage */
    }
  };

  const keepCartInViewport = () => {
    if (!selectBar || selectBar.hidden || !selectBar.classList.contains("is-anchored")) {
      return;
    }
    const rect = selectBar.getBoundingClientRect();
    applyCartPosition(rect.left, rect.top, { persist: true });
  };

  const syncSelectionBar = () => {
    const selected = selectedRows();
    const count = selected.length;
    const canConfirm = selected.some(
      (row) => row.getAttribute("data-can-confirm") === "1"
    );
    const canCancel = selected.some(
      (row) => row.getAttribute("data-can-cancel") === "1"
    );
    const canPending = selected.some(
      (row) => row.getAttribute("data-can-set-pending") === "1"
    );

    const wasHidden = Boolean(selectBar?.hidden);
    if (selectBar) selectBar.hidden = count === 0;
    if (selectCount) selectCount.textContent = `${count} selected`;
    if (selectBadge) {
      selectBadge.textContent = String(count);
      selectBadge.hidden = count === 0;
    }
    if (cartToggle) {
      cartToggle.setAttribute(
        "aria-label",
        count ? `${count} selected receipts` : "Selected receipts"
      );
    }
    if (clearSelectedBtn) clearSelectedBtn.disabled = busy || count === 0;
    if (confirmSelectedBtn) confirmSelectedBtn.disabled = busy || !canConfirm;
    if (cancelSelectedBtn) cancelSelectedBtn.disabled = busy || !canCancel;
    if (pendingSelectedBtn) pendingSelectedBtn.disabled = busy || !canPending;

    if (count === 0) {
      setCartOpen(false);
    } else if (wasHidden) {
      restoreCartPosition();
      refreshIcons();
    }

    allRows().forEach((row) => {
      row.classList.toggle("is-selected", Boolean(rowCheckbox(row)?.checked));
    });

    if (selectAll) {
      const actionable = allRows().filter(
        (row) => isActionable(row) && !row.hidden
      );
      const checked = actionable.filter((row) => rowCheckbox(row)?.checked);
      selectAll.disabled = actionable.length === 0;
      selectAll.checked =
        actionable.length > 0 && checked.length === actionable.length;
      selectAll.indeterminate =
        checked.length > 0 && checked.length < actionable.length;
    }
  };

  const isRowSelected = (row) => Boolean(rowCheckbox(row)?.checked);

  const resetLiveSearchForNext = ({ focus = true } = {}) => {
    if (liveSearch) liveSearch.value = "";
    filterRows();
    if (focus && liveSearch) liveSearch.focus();
  };

  const clearLiveSearch = ({ focus = true } = {}) => {
    resetLiveSearchForNext({ focus });
  };

  const filterRows = () => {
    const query = (liveSearch?.value || "").trim().toLowerCase();
    const tokens = query.split(/\s+/).filter(Boolean);
    let visible = 0;
    let matchVisible = 0;
    const rows = allRows();
    rows.forEach((row) => {
      const selected = isRowSelected(row);
      const haystack = (
        row.getAttribute("data-search-text") ||
        row.textContent ||
        ""
      ).toLowerCase();
      const match =
        !tokens.length || tokens.every((token) => haystack.includes(token));
      // Keep already-selected receipts visible while searching for the next one.
      const show = selected || match;
      row.hidden = !show;
      if (show) visible += 1;
      if (match && !selected) matchVisible += 1;
    });
    const hasRows = rows.length > 0;
    if (noResults) {
      noResults.hidden =
        !hasRows || !query || matchVisible > 0 || selectedRows().length > 0;
    }
    if (table) {
      table.hidden = !hasRows || (visible === 0 && Boolean(query));
    }
    if (emptyEl) emptyEl.hidden = hasRows || Boolean(query);
    syncSelectionBar();
  };

  const clearSelection = () => {
    allRows().forEach((row) => {
      const input = rowCheckbox(row);
      if (input) input.checked = false;
    });
    syncSelectionBar();
  };

  const visibleActionableRows = () =>
    allRows().filter((row) => !row.hidden && isActionable(row));

  const pickBestSearchMatch = () => {
    const query = (liveSearch?.value || "").trim().toLowerCase();
    if (!query) return null;
    const candidates = visibleActionableRows();
    if (!candidates.length) return null;
    const exact = candidates.find(
      (row) =>
        (row.getAttribute("data-receipt-number") || "").toLowerCase() === query
    );
    if (exact) return exact;
    if (candidates.length === 1) return candidates[0];
    return null;
  };

  const selectRow = (row, { clearSearch = true } = {}) => {
    const input = rowCheckbox(row);
    if (!input || input.disabled) return false;
    input.checked = true;
    syncSelectionBar();
    if (clearSearch) {
      resetLiveSearchForNext({ focus: true });
    }
    return true;
  };

  const amountLabel = (row) => {
    if (row.amount_label) return String(row.amount_label);
    if (row.amount == null || row.amount === "") return "—";
    return `KSh ${money(row.amount)}`;
  };

  const roleChecksLabel = (row) => {
    const checks = Array.isArray(row.role_checks) ? row.role_checks : [];
    if (!checks.length) return "";
    const names = checks
      .map((check) => String(check.label || check.role || "").trim())
      .filter(Boolean);
    return names.length ? `Checked: ${names.join(" · ")}` : "";
  };

  const renderRowHtml = (row) => {
    const actionable = Boolean(
      row.can_confirm || row.can_cancel || row.can_set_pending
    );
    const number = escapeHtml(row.number || "");
    const client = escapeHtml(row.client || "—");
    const phone = escapeHtml(row.client_phone || "—");
    const reference = escapeHtml((row.reference || "").trim() || "—");
    const amount = escapeHtml(amountLabel(row));
    const status = escapeHtml(row.status || "");
    const statusLabel = escapeHtml(row.status_label || "");
    const when = escapeHtml(row.when || "");
    const paidWhen = escapeHtml(row.paid_when || "—");
    const paidVia = escapeHtml(row.paid_via || "");
    const checksLabel = escapeHtml(roleChecksLabel(row));
    const searchText = escapeHtml(row.search_text || row.number || "");
    const selectCell = actionable
      ? `<td class="ax-col-select" data-label="Select">
  <label class="ax-select-row">
    <span class="visually-hidden">Select ${number}</span>
    <input type="checkbox" data-ax-confirm-select-row aria-label="Select ${number}">
  </label>
</td>`
      : `<td class="ax-col-select" data-label="Select"><span class="ax-select-na" aria-hidden="true">—</span></td>`;

    return `<tr
  class="ax-receipt-row${actionable ? " is-selectable" : ""}"
  data-receipt-id="${Number(row.receipt_id) || 0}"
  data-shop-id="${Number(row.shop_id) || 0}"
  data-receipt-source="${escapeHtml(row.source || "pos")}"
  data-receipt-number="${number}"
  data-receipt-kind="${escapeHtml(row.kind || "sale")}"
  data-receipt-status="${status}"
  data-can-confirm="${row.can_confirm ? "1" : "0"}"
  data-can-cancel="${row.can_cancel ? "1" : "0"}"
  data-can-set-pending="${row.can_set_pending ? "1" : "0"}"
  data-can-edit-status="${row.can_edit_status ? "1" : "0"}"
  data-require-confirm-details="${
    row.require_mpesa_reference_on_confirm ? "1" : "0"
  }"
  data-check-only="${row.check_only ? "1" : "0"}"
  data-my-role-checked="${row.my_role_checked ? "1" : "0"}"
  data-credit-clear-on-confirm="${row.credit_clear_on_confirm ? "1" : "0"}"
  data-credit-confirm-notice="${escapeHtml(row.credit_confirm_notice || "")}"
  data-search-text="${searchText}"
  tabindex="0"
>
  ${selectCell}
  <td class="ax-cell--primary ax-confirm-receipt-status" data-label="Receipt">
    <div class="ax-confirm-stack">
      <span class="ax-confirm-stack-main">${number}</span>
      <span class="shop-receipt-status ${statusClass(status)}">${statusLabel}</span>
      ${
        checksLabel
          ? `<span class="ax-confirm-stack-sub ax-confirm-checks">${checksLabel}</span>`
          : ""
      }
    </div>
  </td>
  <td class="ax-confirm-client-phone" data-label="Client">
    <div class="ax-confirm-stack">
      <span class="ax-confirm-stack-main">${client}</span>
      <span class="ax-confirm-stack-sub">${phone}</span>
    </div>
  </td>
  <td class="ax-confirm-sold" data-label="Sold">
    <div class="ax-confirm-stack">
      <span class="ax-confirm-stack-main">${escapeHtml(row.sold_by || "—")}</span>
      <span class="ax-confirm-stack-sub">${escapeHtml(
        row.sold_as_label || "—"
      )}</span>
    </div>
  </td>
  <td class="ax-confirm-amount" data-label="Amount">${amount}</td>
  <td class="ax-confirm-ref-paid" data-label="Ref · Paid">
    <div class="ax-confirm-stack">
      <span class="ax-confirm-stack-main ax-confirm-reference">${reference}</span>
      <span class="ax-confirm-stack-sub">${paidWhen}${
        paidVia ? ` · ${paidVia}` : ""
      }</span>
    </div>
  </td>
  <td class="ax-confirm-when" data-label="Printed">${when}</td>
</tr>`;
  };

  const updateFootnote = (total) => {
    if (!footnote) return;
    footnote.textContent = `Showing ${pluralize(
      total,
      countLabel
    )} · pending first, then cancelled, then confirmed`;
  };

  const rowKey = (row) =>
    `${row.getAttribute("data-receipt-source") || "pos"}:${
      row.getAttribute("data-shop-id") || 0
    }:${row.getAttribute("data-receipt-id") || 0}`;

  const renderRows = (rows) => {
    if (!tbody) return;
    // Rows re-render in place (no page reload), so carry the ticked
    // checkboxes over to their refreshed rows — matches the "selected stay
    // where they are" hint.
    const selectedKeys = new Set(selectedRows().map(rowKey));
    tbody.innerHTML = rows.map(renderRowHtml).join("");
    if (selectedKeys.size) {
      allRows().forEach((row) => {
        const input = rowCheckbox(row);
        if (input && selectedKeys.has(rowKey(row))) input.checked = true;
      });
    }
    const total = rows.length;
    updateFootnote(total);
    if (!total) {
      setListState({ empty: true });
      syncSelectionBar();
      return;
    }
    setListState({});
    filterRows();
  };

  const rowsQueryUrl = () => {
    if (!rowsUrl) return "";
    // Prefer the applied URL so async rows match the filtered period on the page.
    const params = new URLSearchParams(window.location.search);
    if (![...params.keys()].length && filtersForm) {
      new FormData(filtersForm).forEach((value, key) => {
        params.append(key, String(value));
      });
    }
    if (!params.has("kind")) {
      const receiptKind = (params.get("receipt_kind") || "").trim().toLowerCase();
      if (receiptKind === "all" || receiptKind === "any") params.set("kind", "all");
      else if (receiptKind === "credit" || receiptKind === "credits") {
        params.set("kind", "credit");
      } else if (receiptKind === "sale" || receiptKind === "sales") {
        params.set("kind", "sale");
      } else {
        params.set("kind", "all");
      }
    }
    if (!params.has("range")) {
      const now = new Date();
      const date = [
        now.getFullYear(),
        String(now.getMonth() + 1).padStart(2, "0"),
        String(now.getDate()).padStart(2, "0"),
      ].join("-");
      params.set("range", "day");
      params.set("date", date);
    }
    const qs = params.toString();
    return qs ? `${rowsUrl}?${qs}` : rowsUrl;
  };

  const loadRows = async () => {
    if (!rowsUrl) {
      setListState({ empty: allRows().length === 0 });
      syncSelectionBar();
      return;
    }
    const seq = ++rowsSeq;
    setListState({ loading: true });
    if (selectAll) {
      selectAll.checked = false;
      selectAll.indeterminate = false;
      selectAll.disabled = true;
    }
    try {
      const res = await fetch(rowsQueryUrl(), {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      const data = await res.json().catch(() => ({}));
      if (seq !== rowsSeq) return;
      if (!res.ok || !data.ok) {
        setListState({ error: true });
        if (footnote) footnote.textContent = "Could not load receipts.";
        return;
      }
      countLabel = data.count_label || "receipt";
      if (periodEl && data.report_period_label) {
        periodEl.textContent = data.report_period_label;
      }
      renderRows(Array.isArray(data.rows) ? data.rows : []);
    } catch (_err) {
      if (seq !== rowsSeq) return;
      setListState({ error: true });
      if (footnote) footnote.textContent = "Could not load receipts.";
    }
  };

  // After a successful mutation: either refresh just the rows (confirm-
  // receipts page) or reload the page (embedded hosts whose surrounding
  // figures change too — day-session till edit sets data-reload-on-change).
  const afterMutation = () => {
    if (reloadOnChange) {
      window.location.reload();
      return;
    }
    loadRows();
  };

  const closeModal = () => {
    if (!modal) return;
    modal.hidden = true;
    document.body.classList.remove("workspace-modal-open");
    currentDetail = null;
    currentShopId = null;
    autoConfirmOnLoad = false;
    confirmMode = false;
    uncheckMode = false;
    confirmVerified = false;
    busy = false;
  };

  const openModal = () => {
    if (!modal) return;
    modal.hidden = false;
    document.body.classList.add("workspace-modal-open");
    refreshIcons();
  };

  const setActionBusy = (on) => {
    busy = Boolean(on);
    syncActionButtons();
    syncSelectionBar();
  };

  const isCreditReceipt = (receipt = {}) =>
    Boolean(receipt.is_credit || receipt.kind === "credit");

  const creditDueValue = (receipt = {}) => {
    const due = Number(receipt.credit_due);
    if (Number.isFinite(due) && due > 0) return due;
    const total = Number(receipt.total);
    const paid = Number(receipt.amount_paid);
    if (Number.isFinite(total)) {
      const bal = total - (Number.isFinite(paid) ? paid : 0);
      return bal > 0 ? bal : 0;
    }
    return 0;
  };

  const setConfirmStatus = (message, { ok = false, error = false } = {}) => {
    const el = modalBody?.querySelector("[data-confirm-status]");
    if (!el) return;
    el.textContent = message || "";
    el.classList.toggle("is-ok", ok);
    el.classList.toggle("is-error", error);
  };

  const confirmFieldValues = () => {
    const receipt = currentDetail?.receipt || {};
    const paymentDate = (
      modalBody?.querySelector("[data-confirm-payment-date]")?.value || ""
    ).trim();
    const paymentTime = (
      modalBody?.querySelector("[data-confirm-payment-time]")?.value || ""
    ).trim();
    const paymentAt =
      paymentDate && paymentTime ? `${paymentDate}T${paymentTime}` : "";
    const ref = (
      modalBody?.querySelector("[data-confirm-mpesa-ref]")?.value || ""
    ).trim();
    const amount = (
      modalBody?.querySelector("[data-confirm-credit-amount]")?.value || ""
    ).trim();
    const existingRef = String(receipt.mpesa_receipt_number || "").trim();
    const requireDetails = Boolean(receipt.require_mpesa_reference_on_confirm);
    const credit = isCreditReceipt(receipt);
    const due = creditDueValue(receipt);
    const method = (
      modalBody?.querySelector("[data-confirm-payment-method]")?.value || ""
    )
      .trim()
      .toLowerCase();
    const targetKind = (
      modalBody?.querySelector("[data-confirm-receipt-kind]")?.value || ""
    )
      .trim()
      .toLowerCase();
    const creditDue = (
      modalBody?.querySelector("[data-confirm-credit-due]")?.value || ""
    ).trim();
    const clientName = (
      modalBody?.querySelector("[data-confirm-client-name]")?.value || ""
    ).trim();
    const clientPhone = (
      modalBody?.querySelector("[data-confirm-client-phone]")?.value || ""
    ).trim();
    const cashAmount = (
      modalBody?.querySelector("[data-confirm-cash-amount]")?.value || ""
    ).trim();
    const mpesaAmount = (
      modalBody?.querySelector("[data-confirm-mpesa-amount]")?.value || ""
    ).trim();
    const cardAmount = (
      modalBody?.querySelector("[data-confirm-card-amount]")?.value || ""
    ).trim();
    const tillAmount = (
      modalBody?.querySelector("[data-confirm-till-amount]")?.value || ""
    ).trim();
    return {
      paymentAt,
      paymentDate,
      paymentTime,
      ref,
      amount,
      existingRef,
      requireDetails,
      credit,
      due,
      method,
      targetKind,
      creditDue,
      clientName,
      clientPhone,
      kindChanged:
        Boolean(targetKind) &&
        targetKind !== String(receipt.kind || "").toLowerCase(),
      cashAmount,
      mpesaAmount,
      cardAmount,
      tillAmount,
      refApplies: confirmRefApplies(),
    };
  };

  const confirmMethodRequired = () => {
    const wrap = modalBody?.querySelector("[data-confirm-paidby-wrap]");
    return Boolean(wrap) && !wrap.hidden;
  };

  const syncSubmitConfirm = () => {
    if (!submitConfirmBtn) return;
    const {
      paymentAt,
      ref,
      amount,
      existingRef,
      requireDetails,
      credit,
      due,
      method,
      targetKind,
      kindChanged,
      clientName,
      clientPhone,
      cashAmount,
      mpesaAmount,
      cardAmount,
      tillAmount,
      refApplies,
    } = confirmFieldValues();
    const saleConvert = kindChanged && targetKind === "sale";
    const clientRules = confirmClientRules();
    const clientOk =
      !kindChanged ||
      !clientRules.visible ||
      ((!clientRules.nameRequired || Boolean(clientName)) &&
        (!clientRules.phoneRequired || Boolean(clientPhone)) &&
        (!clientRules.pairRequired || clientName || clientPhone));
    const detailsOk =
      (kindChanged && !saleConvert) ||
      !requireDetails ||
      (Boolean(paymentAt) &&
        (!refApplies || Boolean(ref) || Boolean(existingRef)));
    const amountOk =
      kindChanged ||
      !credit ||
      due <= 0 ||
      (Boolean(amount) && Number(amount) > 0);
    const splitValues = {
      cash: cashAmount,
      mpesa: mpesaAmount,
      card: cardAmount,
      till: tillAmount,
    };
    const splitChannels = confirmMethodChannels(method);
    const splitOk =
      (kindChanged && !saleConvert) ||
      credit ||
      splitChannels.length < 2 ||
      splitChannels.every(
        (channel) =>
          Boolean(splitValues[channel]) &&
          Number.isFinite(Number(splitValues[channel]))
      );
    const methodOk = !confirmMethodRequired() || Boolean(method);
    const checkOnly =
      uncheckMode || Boolean(currentDetail?.receipt?.check_only);
    submitConfirmBtn.disabled = checkOnly
      ? !(confirmMode && !busy && confirmVerified)
      : !(
          confirmMode &&
          !busy &&
          confirmVerified &&
          detailsOk &&
          amountOk &&
          splitOk &&
          clientOk &&
          methodOk
        );
  };

  const syncActionButtons = () => {
    const receipt = currentDetail?.receipt || {};
    if (startConfirmBtn) {
      startConfirmBtn.hidden = confirmMode || !receipt.can_confirm;
      startConfirmBtn.disabled = busy;
    }
    if (setPendingBtn) {
      setPendingBtn.hidden = confirmMode || !receipt.can_set_pending;
      setPendingBtn.disabled = busy;
    }
    if (setCancelledBtn) {
      setCancelledBtn.hidden = confirmMode || !receipt.can_cancel;
      setCancelledBtn.disabled = busy;
    }
    if (cancelConfirmBtn) {
      cancelConfirmBtn.hidden = !confirmMode;
      cancelConfirmBtn.disabled = busy;
    }
    if (uncheckBtn) {
      uncheckBtn.hidden = confirmMode || !receipt.can_uncheck;
      uncheckBtn.disabled = busy;
    }
    if (submitConfirmBtn) {
      submitConfirmBtn.hidden = !confirmMode;
      if (!confirmMode) {
        submitConfirmBtn.disabled = true;
      } else {
        syncSubmitConfirm();
      }
    }
  };

  const setConfirmMode = (on) => {
    const receipt = currentDetail?.receipt || {};
    confirmMode = Boolean(on);
    const panel = modalBody?.querySelector("[data-confirm-panel]");
    const detailPanel = modalBody?.querySelector("[data-detail-panel]");
    if (panel) panel.hidden = !confirmMode;
    if (detailPanel) detailPanel.hidden = confirmMode;
    syncActionButtons();
    if (!confirmMode) {
      confirmVerified = false;
      syncSubmitConfirm();
      return;
    }
    confirmVerified = false;
    const codeInput = modalBody?.querySelector("[data-confirm-login-code]");
    if (codeInput) codeInput.value = "";
    const parts = defaultConfirmPaymentParts(receipt);
    const paymentDate = modalBody?.querySelector("[data-confirm-payment-date]");
    const paymentTime = modalBody?.querySelector("[data-confirm-payment-time]");
    if (paymentDate) paymentDate.value = parts.date;
    if (paymentTime) paymentTime.value = parts.time;
    const refInput = modalBody?.querySelector("[data-confirm-mpesa-ref]");
    if (refInput && !refInput.value) {
      refInput.value = String(receipt.mpesa_receipt_number || "").trim();
    }
    // Check-only / uncheck flows keep just the staff code — the payment
    // detail fields only matter to a finaliser's real confirm.
    const checkOnly = uncheckMode || Boolean(receipt.check_only);
    const fieldsWrap = panel?.querySelector(".shop-receipt-confirm-fields");
    if (fieldsWrap) fieldsWrap.hidden = checkOnly;
    const leadEl = panel?.querySelector("[data-confirm-lead]");
    if (leadEl) {
      if (uncheckMode) {
        const roleLabel = String(
          currentDetail?.receipt?.my_role_label || "this role"
        );
        leadEl.textContent = `Enter a staff 6-digit ID from ${roleLabel} to remove their check.`;
      } else if (receipt.check_only) {
        leadEl.textContent =
          "Record this role's check — a designated confirmer still finalises the receipt.";
      }
    }
    syncConfirmKindFields();
    syncConfirmCodeField();
    const amountInput = modalBody?.querySelector("[data-confirm-credit-amount]");
    if (amountInput) {
      const due = creditDueValue(receipt);
      amountInput.value = due > 0 ? String(due) : "";
    }
    window.setTimeout(() => {
      const focusEl = [
        "[data-confirm-credit-amount]",
        "[data-confirm-payment-method]",
        "[data-confirm-mpesa-ref]",
        "[data-confirm-login-code]",
      ]
        .map((sel) => modalBody?.querySelector(sel))
        .find((el) => el && !el.closest("[hidden]"));
      focusEl?.focus?.({ preventScroll: true });
    }, 40);
    const creditNotice = String(receipt.credit_confirm_notice || "").trim();
    const codeNeeded = confirmCodeRequired();
    setConfirmStatus(
      uncheckMode
        ? "Enter the staff 6-digit ID to remove the check."
        : receipt.check_only
          ? codeNeeded
            ? "Enter the staff 6-digit ID to record the check."
            : "Record this role's check — a designated confirmer still finalises the receipt."
          : creditNotice ||
              (codeNeeded
                ? confirmMethodRequired()
                  ? "Select how the receipt was paid, then enter the staff 6-digit ID to confirm."
                  : receipt.require_mpesa_reference_on_confirm &&
                      confirmRefApplies()
                    ? "Payment time defaults to now. Enter the reference number and staff 6-digit ID."
                    : "Payment time defaults to now. Enter staff 6-digit ID to confirm."
                : confirmMethodRequired()
                  ? "Select how the receipt was paid, then confirm."
                  : receipt.require_mpesa_reference_on_confirm &&
                      confirmRefApplies()
                    ? "Payment time defaults to now. Enter the reference number, then confirm."
                    : "Payment time defaults to now. Confirm to update this receipt.")
    );
    syncSubmitConfirm();
    refreshIcons();
  };

  const verifyStaffCode = async () => {
    const codeInput = modalBody?.querySelector("[data-confirm-login-code]");
    const code = (codeInput?.value || "").trim();
    const current = ++verifySeq;
    if (code.length < 6) {
      confirmVerified = false;
      setConfirmStatus(
        code.length
          ? `Enter ${6 - code.length} more digit${6 - code.length === 1 ? "" : "s"}.`
          : "Enter an active staff 6-digit ID to authorise confirmation."
      );
      syncSubmitConfirm();
      return;
    }
    if (!verifyUrl) {
      confirmVerified = false;
      setConfirmStatus("Verification is unavailable.", { error: true });
      syncSubmitConfirm();
      return;
    }
    setConfirmStatus("Checking staff ID…");
    try {
      const body = new URLSearchParams({ login_code: code });
      const res = await fetch(verifyUrl, {
        method: "POST",
        headers: {
          "Content-Type": "application/x-www-form-urlencoded",
          "X-CSRFToken": getCsrf(),
        },
        credentials: "same-origin",
        body,
      });
      const data = await res.json().catch(() => ({}));
      if (current !== verifySeq) return;
      const ok = Boolean(res.ok && data.ok);
      confirmVerified = ok;
      setConfirmStatus(
        ok
          ? `Authorised${data.name ? `: ${data.name}` : ""}.`
          : data.error || "Invalid staff ID.",
        { ok, error: !ok }
      );
      syncSubmitConfirm();
    } catch (_err) {
      if (current !== verifySeq) return;
      confirmVerified = false;
      setConfirmStatus("Could not verify staff ID.", { error: true });
      syncSubmitConfirm();
    }
  };

  const scheduleVerify = () => {
    window.clearTimeout(verifyTimer);
    verifyTimer = window.setTimeout(verifyStaffCode, 280);
  };

  const round2 = (n) => Math.round(n * 100) / 100;

  const CONFIRM_METHOD_CHANNELS = {
    cash: ["cash"],
    mpesa: ["mpesa"],
    card: ["card"],
    till: ["till"],
    both: ["cash", "mpesa"],
    cash_card: ["cash", "card"],
    cash_till: ["cash", "till"],
    mpesa_card: ["mpesa", "card"],
    mpesa_till: ["mpesa", "till"],
    card_till: ["card", "till"],
    cash_mpesa_card: ["cash", "mpesa", "card"],
    cash_mpesa_till: ["cash", "mpesa", "till"],
    cash_card_till: ["cash", "card", "till"],
    mpesa_card_till: ["mpesa", "card", "till"],
    cash_mpesa_card_till: ["cash", "mpesa", "card", "till"],
  };
  const CONFIRM_CHANNEL_LABELS = {
    cash: "Cash",
    mpesa: "M-Pesa",
    card: "Card",
    till: "M-Pesa Till",
  };
  const confirmMethodChannels = (method) =>
    CONFIRM_METHOD_CHANNELS[String(method || "").toLowerCase()] || [];
  const confirmMethodNeedsRef = (method) =>
    confirmMethodChannels(method).some((channel) => channel !== "cash");
  const confirmTargetKind = () => {
    const current = String(
      currentDetail?.receipt?.kind || ""
    ).toLowerCase();
    const select = modalBody?.querySelector("[data-confirm-receipt-kind]");
    if (!select) return current;
    return String(select.value || "").toLowerCase() || current;
  };
  const confirmKindChanged = () => {
    const current = String(
      currentDetail?.receipt?.kind || ""
    ).toLowerCase();
    const target = confirmTargetKind();
    return Boolean(target) && target !== current;
  };
  const confirmCodeRequired = () => {
    // Direct confirm skips the authorising staff ID — the viewing profile's
    // own confirm-receipts permission carries the confirm (same as a bulk
    // confirm). A receipt-type change or an uncheck still needs a code.
    if (!directConfirm) return true;
    if (uncheckMode) return true;
    const receipt = currentDetail?.receipt || {};
    if (receipt.check_only) return false;
    return confirmKindChanged();
  };
  const syncConfirmCodeField = () => {
    const wrap = modalBody?.querySelector("[data-confirm-code-wrap]");
    if (!wrap) return;
    const required = confirmCodeRequired();
    const wasRequired = !wrap.hidden;
    wrap.hidden = !required;
    const code = (
      wrap.querySelector("[data-confirm-login-code]")?.value || ""
    ).trim();
    if (required) {
      confirmVerified = confirmVerified && code.length === 6;
      if (!wasRequired) {
        setConfirmStatus(
          "Enter an active staff 6-digit ID to authorise confirmation."
        );
      }
    } else {
      confirmVerified = true;
      if (wasRequired) {
        setConfirmStatus("Confirm to update this receipt.");
      }
    }
  };
  const confirmClientRules = () => {
    const receipt = currentDetail?.receipt || {};
    const collect = Boolean(receipt.collect_client_data);
    const target = confirmTargetKind();
    return {
      visible: confirmKindChanged(),
      nameRequired: collect && Boolean(receipt.require_client_name),
      phoneRequired:
        collect &&
        (Boolean(receipt.require_client_phone) ||
          (target === "credit" &&
            Boolean(receipt.credit_whatsapp_required))),
      pairRequired:
        collect && (target === "credit" || target === "quotation"),
    };
  };
  const confirmRefApplies = () => {
    const receipt = currentDetail?.receipt || {};
    if (confirmKindChanged()) {
      // A kind change only collects payment details when converting to a sale.
      if (confirmTargetKind() !== "sale") return false;
      const select = modalBody?.querySelector("[data-confirm-payment-method]");
      if (!select) return true;
      return confirmMethodNeedsRef(select.value);
    }
    if (isCreditReceipt(receipt)) return true;
    const select = modalBody?.querySelector("[data-confirm-payment-method]");
    if (!select) return true;
    return confirmMethodNeedsRef(select.value);
  };
  const syncConfirmRefField = () => {
    const wrap = modalBody?.querySelector("[data-confirm-mpesa-ref-wrap]");
    if (!wrap) return;
    const input = wrap.querySelector("[data-confirm-mpesa-ref]");
    const visible = confirmRefApplies();
    wrap.hidden = !visible;
    if (input) {
      const required =
        visible &&
        Boolean(currentDetail?.receipt?.require_mpesa_reference_on_confirm);
      input.required = required;
      input.setAttribute("aria-required", required ? "true" : "false");
    }
  };

  const confirmReceiptTotal = () => {
    const n = Number(currentDetail?.receipt?.total || 0);
    return Number.isFinite(n) ? n : 0;
  };

  const syncConfirmPaymentSplit = () => {
    const select = modalBody?.querySelector("[data-confirm-payment-method]");
    const wrap = modalBody?.querySelector("[data-confirm-split-wrap]");
    if (!select || !wrap) return;
    const channels = confirmMethodChannels(select.value);
    wrap.hidden = channels.length < 2;
    if (channels.length < 2) return;
    const receipt = currentDetail?.receipt || {};
    for (const channel of ["cash", "mpesa", "card", "till"]) {
      const field = wrap.querySelector(`[data-confirm-split-${channel}]`);
      const input = wrap.querySelector(`[data-confirm-${channel}-amount]`);
      const on = channels.includes(channel);
      if (field) field.hidden = !on;
      if (input && on && input.value === "") {
        input.value = String(receipt[`${channel}_amount`] ?? "");
      }
    }
  };

  const syncConfirmKindFields = () => {
    const receipt = currentDetail?.receipt || {};
    const isCreditSrc = isCreditReceipt(receipt);
    const target = confirmTargetKind();
    const changed = confirmKindChanged();
    const saleTarget = changed && target === "sale";
    const paidbyWrap = modalBody?.querySelector("[data-confirm-paidby-wrap]");
    const splitWrap = modalBody?.querySelector("[data-confirm-split-wrap]");
    const creditAmtWrap = modalBody?.querySelector(
      "[data-confirm-credit-amount-wrap]"
    );
    const dueWrap = modalBody?.querySelector("[data-confirm-credit-due-wrap]");
    const paidAtWrap = modalBody?.querySelector(
      "[data-confirm-payment-at-wrap]"
    );
    const clientWrap = modalBody?.querySelector("[data-confirm-client-wrap]");
    if (clientWrap) {
      const rules = confirmClientRules();
      clientWrap.hidden = !changed;
      const nameHint = clientWrap.querySelector(
        "[data-confirm-client-name-hint]"
      );
      const phoneHint = clientWrap.querySelector(
        "[data-confirm-client-phone-hint]"
      );
      const nameRequired = rules.nameRequired || rules.pairRequired;
      const phoneRequired = rules.phoneRequired || rules.pairRequired;
      if (nameHint) {
        nameHint.textContent = nameRequired ? "(required)" : "(optional)";
      }
      if (phoneHint) {
        phoneHint.textContent = phoneRequired ? "(required)" : "(optional)";
      }
      const nameInput = clientWrap.querySelector("[data-confirm-client-name]");
      const phoneInput = clientWrap.querySelector(
        "[data-confirm-client-phone]"
      );
      nameInput?.setAttribute("aria-required", nameRequired ? "true" : "false");
      phoneInput?.setAttribute(
        "aria-required",
        phoneRequired ? "true" : "false"
      );
    }
    if (paidbyWrap) paidbyWrap.hidden = changed ? !saleTarget : isCreditSrc;
    if (creditAmtWrap) creditAmtWrap.hidden = changed || !isCreditSrc;
    if (dueWrap) dueWrap.hidden = !(changed && target === "credit");
    if (paidAtWrap) paidAtWrap.hidden = changed && !saleTarget;
    if (changed && !saleTarget) {
      if (splitWrap) splitWrap.hidden = true;
    } else {
      syncConfirmPaymentSplit();
    }
    syncConfirmRefField();
    syncConfirmCodeField();
  };

  const autoBalanceSplit = (edited) => {
    const select = modalBody?.querySelector("[data-confirm-payment-method]");
    const wrap = modalBody?.querySelector("[data-confirm-split-wrap]");
    if (!select || !wrap) return;
    const channels = confirmMethodChannels(select.value);
    if (channels.length < 2) return;
    const inputs = channels
      .map((channel) =>
        wrap.querySelector(`[data-confirm-${channel}-amount]`)
      )
      .filter(Boolean);
    const n = Number(edited.value);
    if (edited.value === "" || !Number.isFinite(n)) return;
    let remaining = round2(Math.max(0, confirmReceiptTotal() - n));
    const others = inputs.filter((el) => el !== edited);
    others.forEach((el, index) => {
      const value =
        index === others.length - 1
          ? Math.max(0, remaining)
          : Math.max(0, round2(remaining / (others.length - index)));
      el.value = String(value);
      remaining = round2(remaining - value);
    });
  };

  const renderDetail = (payload) => {
    const receipt = payload.receipt || {};
    // The confirm/set-status responses rebuild the detail payload without the
    // viewer's capability flags — carry it forward so the type select survives.
    if (
      receipt.can_change_kind === undefined &&
      currentDetail?.receipt?.can_change_kind !== undefined
    ) {
      receipt.can_change_kind = currentDetail.receipt.can_change_kind;
    }
    currentDetail = payload;
    if (modalTitle) {
      modalTitle.textContent = receipt.tally_code || receipt.receipt_number || "Receipt";
    }
    if (modalActions) modalActions.hidden = false;
    confirmMode = false;
    uncheckMode = false;
    confirmVerified = false;
    syncActionButtons();

    const lines = receipt.lines || [];
    const itemsHtml = lines
      .map((line) => {
        const serials = (line.serial_numbers || [])
          .map((s) => `<code>${escapeHtml(s)}</code>`)
          .join(" ");
        const returnedNote =
          line.returned_quantity > 0
            ? `<span class="shop-receipt-muted">Returned ${line.returned_quantity} of ${line.quantity}</span>`
            : "";
        return `<li class="shop-receipt-sheet-line">
  <div class="shop-receipt-sheet-line-item">
    <strong>${escapeHtml(line.item_name)}</strong>
    ${returnedNote}
    ${serials ? `<div class="shop-receipt-serials">${serials}</div>` : ""}
  </div>
  <span class="shop-receipt-sheet-line-qty">${line.remaining_quantity}<span class="shop-receipt-muted"> / ${line.quantity}</span></span>
  <span class="shop-receipt-sheet-line-price">${escapeHtml(money(line.unit_price))}</span>
  <span class="shop-receipt-sheet-line-total">${escapeHtml(money(line.remaining_total))}</span>
</li>`;
      })
      .join("");

    const existingRef = String(receipt.mpesa_receipt_number || "").trim();
    const requireConfirmDetails = Boolean(
      receipt.require_mpesa_reference_on_confirm
    );
    const optionalHint = requireConfirmDetails ? "required" : "optional";
    const paymentParts = defaultConfirmPaymentParts(receipt);
    const requiredAttrs = requireConfirmDetails
      ? `required aria-required="true"`
      : `aria-required="false"`;
    const isCredit = isCreditReceipt(receipt);
    const dueValue = creditDueValue(receipt);
    const creditAmountField = isCredit
      ? `<div class="shop-receipt-mpesa-ref" data-confirm-credit-amount-wrap>
      <label class="shop-receipt-mpesa-ref-label" for="ax-confirm-credit-amount">
        Confirm amount
        <span class="shop-receipt-muted">(due KSh ${escapeHtml(
          money(dueValue)
        )})</span>
      </label>
      <input
        id="ax-confirm-credit-amount"
        class="shop-receipt-mpesa-ref-input"
        type="number"
        name="amount"
        min="0.01"
        step="0.01"
        max="${escapeHtml(String(dueValue || ""))}"
        value="${escapeHtml(dueValue > 0 ? String(dueValue) : "")}"
        inputmode="decimal"
        data-confirm-credit-amount
        required
        aria-required="true"
      >
    </div>`
      : "";
    const methodLabels = {
      cash: "Cash",
      mpesa: "M-Pesa",
      card: "Card",
      till: "M-Pesa Till",
      both: "Cash + M-Pesa",
      cash_card: "Cash + Card",
      cash_till: "Cash + Till",
      mpesa_card: "M-Pesa + Card",
      mpesa_till: "M-Pesa + Till",
      card_till: "Card + Till",
      cash_mpesa_card: "Cash + M-Pesa + Card",
      cash_mpesa_till: "Cash + M-Pesa + Till",
      cash_card_till: "Cash + Card + Till",
      mpesa_card_till: "M-Pesa + Card + Till",
      cash_mpesa_card_till: "Cash + M-Pesa + Card + Till",
    };
    const currentMethod = String(receipt.payment_method || "")
      .trim()
      .toLowerCase();
    const saleMethod = methodLabels[currentMethod] ? currentMethod : "";
    const sourceKind = String(receipt.kind || "").toLowerCase();
    const canChangeKind =
      Boolean(receipt.can_change_kind) &&
      (sourceKind === "sale" || sourceKind === "credit");
    const KIND_LABELS = {
      sale: "Sale",
      credit: "Credit",
      gift: "Gift",
      quotation: "Quotation",
    };
    const kindField = canChangeKind
      ? `<div class="shop-receipt-mpesa-ref">
      <label class="shop-receipt-mpesa-ref-label" for="ax-confirm-receipt-kind">
        Receipt type
      </label>
      <select
        id="ax-confirm-receipt-kind"
        class="shop-receipt-mpesa-ref-input"
        name="receipt_kind"
        data-confirm-receipt-kind
      >
        ${Object.entries(KIND_LABELS)
          .map(
            ([value, label]) =>
              `<option value="${value}"${
                value === sourceKind ? " selected" : ""
              }>${label}</option>`
          )
          .join("")}
      </select>
    </div>`
      : "";
    const creditDueField = canChangeKind
      ? `<div class="shop-receipt-mpesa-ref" data-confirm-credit-due-wrap hidden>
      <label class="shop-receipt-mpesa-ref-label" for="ax-confirm-credit-due">
        Payment due date
        <span class="shop-receipt-muted">(optional)</span>
      </label>
      <input
        id="ax-confirm-credit-due"
        class="shop-receipt-mpesa-ref-input"
        type="date"
        name="credit_due_date"
        data-confirm-credit-due
      >
    </div>`
      : "";
    const clientField = canChangeKind
      ? `<div class="shop-receipt-confirm-datetime" data-confirm-client-wrap hidden>
      <div class="shop-receipt-mpesa-ref">
        <label class="shop-receipt-mpesa-ref-label" for="ax-confirm-client-name">
          Client name
          <span class="shop-receipt-muted" data-confirm-client-name-hint>(optional)</span>
        </label>
        <input
          id="ax-confirm-client-name"
          class="shop-receipt-mpesa-ref-input"
          type="text"
          name="client_name"
          value="${escapeHtml(receipt.client_name || "")}"
          maxlength="200"
          autocomplete="off"
          data-confirm-client-name
        >
      </div>
      <div class="shop-receipt-mpesa-ref">
        <label class="shop-receipt-mpesa-ref-label" for="ax-confirm-client-phone">
          Client phone
          <span class="shop-receipt-muted" data-confirm-client-phone-hint>(optional)</span>
        </label>
        <input
          id="ax-confirm-client-phone"
          class="shop-receipt-mpesa-ref-input"
          type="tel"
          name="client_phone"
          value="${escapeHtml(receipt.client_phone || "")}"
          maxlength="40"
          autocomplete="off"
          data-confirm-client-phone
        >
      </div>
    </div>`
      : "";
    let paidByField = "";
    let paymentSplitField = "";
    if ((!isCredit && saleMethod) || canChangeKind) {
      const enabledMethods = (
        Array.isArray(receipt.payment_methods) && receipt.payment_methods.length
          ? receipt.payment_methods
          : ["cash", "mpesa", "both"]
      )
        .map((m) => String(m || "").toLowerCase())
        .filter((m) => methodLabels[m]);
      // A credit converts to a sale by collecting the balance in one payment —
      // only single-channel methods apply. Other sources keep the full list.
      const optionMethods = isCredit
        ? enabledMethods.filter((m) => confirmMethodChannels(m).length === 1)
        : enabledMethods;
      if (saleMethod && !optionMethods.includes(saleMethod)) {
        optionMethods.push(saleMethod);
      }
      const paidByOptions = optionMethods
        .map(
          (m) =>
            `<option value="${m}">${escapeHtml(methodLabels[m])}</option>`
        )
        .join("");
      paidByField = `<div class="shop-receipt-mpesa-ref" data-confirm-paidby-wrap${
        isCredit ? " hidden" : ""
      }>
      <label class="shop-receipt-mpesa-ref-label" for="ax-confirm-payment-method">
        Paid by
      </label>
      <select
        id="ax-confirm-payment-method"
        class="shop-receipt-mpesa-ref-input"
        name="payment_method"
        data-confirm-payment-method
        required
        aria-required="true"
      >
        <option value="" disabled selected>Select payment method</option>
        ${paidByOptions}
      </select>
    </div>`;
    }
    if (!isCredit && saleMethod) {
      const saleChannels = confirmMethodChannels(saleMethod);
      const splitFieldFor = (channel) => {
        const on = saleChannels.includes(channel);
        const stored = on ? String(receipt[`${channel}_amount`] ?? "") : "";
        const fallback =
          !on && saleChannels.length === 1 && saleChannels[0] === channel
            ? String(receipt.total ?? "")
            : stored;
        return `<div class="shop-receipt-mpesa-ref" data-confirm-split-${channel}${
          on ? "" : " hidden"
        }>
        <label class="shop-receipt-mpesa-ref-label" for="ax-confirm-${channel}-amount">
          ${CONFIRM_CHANNEL_LABELS[channel]} amount
        </label>
        <input
          id="ax-confirm-${channel}-amount"
          class="shop-receipt-mpesa-ref-input"
          type="number"
          name="${channel}_amount"
          min="0"
          step="0.01"
          value="${escapeHtml(fallback)}"
          inputmode="decimal"
          data-confirm-${channel}-amount
        >
      </div>`;
      };
      paymentSplitField = `<div class="shop-receipt-confirm-datetime" data-confirm-split-wrap${
        saleChannels.length > 1 ? "" : " hidden"
      }>
      ${splitFieldFor("cash")}
      ${splitFieldFor("mpesa")}
      ${splitFieldFor("card")}
      ${splitFieldFor("till")}
    </div>`;
    }
    const refAppliesInitial =
      isCredit || !saleMethod || confirmMethodNeedsRef(saleMethod);
    const refAttrs =
      requireConfirmDetails && refAppliesInitial
        ? requiredAttrs
        : `aria-required="false"`;
    const confirmLead = isCredit
      ? "Enter the amount received. Full balance clears and confirms the credit; a smaller amount records a partial confirmation."
      : "Confirm this sale. Payment date & time default to now — adjust them if the payment happened earlier, then confirm.";
    const confirmPanelHtml = `<div class="shop-receipt-return shop-receipt-confirm" data-confirm-panel hidden>
  <p class="shop-receipt-muted" data-confirm-lead>
    ${confirmLead}
    ${
      requireConfirmDetails
        ? "Reference number is compulsory for M-Pesa and Card payments."
        : "Reference number is optional."
    }
  </p>
  <div class="shop-receipt-card shop-receipt-card--confirm">
    <div class="shop-receipt-confirm-fields">
      ${kindField}
      ${paidByField}
      ${paymentSplitField}
      ${creditDueField}
      ${clientField}
      ${creditAmountField}
      <div class="shop-receipt-confirm-datetime" data-confirm-payment-at-wrap>
        <div class="shop-receipt-mpesa-ref">
          <label class="shop-receipt-mpesa-ref-label" for="ax-confirm-payment-date">
            Payment date
            <span class="shop-receipt-muted">(${optionalHint})</span>
          </label>
          <input
            id="ax-confirm-payment-date"
            class="shop-receipt-mpesa-ref-input"
            type="date"
            name="payment_date"
            value="${escapeHtml(paymentParts.date)}"
            data-confirm-payment-date
            ${requiredAttrs}
          >
        </div>
        <div class="shop-receipt-mpesa-ref">
          <label class="shop-receipt-mpesa-ref-label" for="ax-confirm-payment-time">
            Payment time
            <span class="shop-receipt-muted">(${optionalHint})</span>
          </label>
          <input
            id="ax-confirm-payment-time"
            class="shop-receipt-mpesa-ref-input"
            type="time"
            name="payment_time"
            value="${escapeHtml(paymentParts.time)}"
            data-confirm-payment-time
            ${requiredAttrs}
          >
        </div>
      </div>
      <div class="shop-receipt-mpesa-ref" data-confirm-mpesa-ref-wrap${
        refAppliesInitial ? "" : " hidden"
      }>
        <label class="shop-receipt-mpesa-ref-label" for="ax-confirm-mpesa-ref">
          Reference number
          <span class="shop-receipt-muted">(${optionalHint})</span>
        </label>
        <input
          id="ax-confirm-mpesa-ref"
          class="shop-receipt-mpesa-ref-input"
          type="text"
          name="mpesa_receipt_number"
          value="${escapeHtml(existingRef)}"
          placeholder="e.g. TKL4X2ABCD"
          maxlength="40"
          autocomplete="off"
          spellcheck="false"
          data-confirm-mpesa-ref
          ${refAttrs}
        >
      </div>
    </div>
  </div>
  <label class="shop-cart-input shop-receipt-return-code" data-confirm-code-wrap>
    <span>Staff 6-digit ID</span>
    <input
      type="password"
      inputmode="numeric"
      maxlength="6"
      autocomplete="one-time-code"
      placeholder="••••••"
      data-confirm-login-code
    >
  </label>
  <p class="shop-receipts-status" data-confirm-status>
    Enter an active staff 6-digit ID to authorise confirmation.
  </p>
</div>`;
    const creditNotice = String(receipt.credit_confirm_notice || "").trim();
    const creditNoticeHtml = creditNotice
      ? `<p class="shop-receipts-status" data-credit-confirm-notice>${escapeHtml(
          creditNotice
        )}</p>`
      : "";
    const detailStatus = receipt.is_partial_confirmation
      ? "partial_confirmation"
      : receipt.status;

    const clientLine = receipt.client_name
      ? `${receipt.client_name}${
          receipt.client_phone ? ` · ${receipt.client_phone}` : ""
        }`
      : receipt.client_phone || "";
    const paidAtLabel = String(
      receipt.confirmed_payment_label || ""
    ).trim();
    const paymentSplitParts = confirmMethodChannels(receipt.payment_method)
      .filter(
        (channel) =>
          confirmMethodChannels(receipt.payment_method).length > 1 &&
          receipt[`${channel}_amount`] != null &&
          receipt[`${channel}_amount`] !== ""
      )
      .map(
        (channel) =>
          `${CONFIRM_CHANNEL_LABELS[channel]} KSh ${money(
            receipt[`${channel}_amount`]
          )}`
      );
    const paymentSplitLabel = paymentSplitParts.join(" + ");
    const paymentRow =
      receipt.kind === "sale" || receipt.payment_label
        ? `<div><dt>Payment</dt><dd>${escapeHtml(
            receipt.payment_label || "—"
          )}${paymentSplitLabel ? ` · ${escapeHtml(paymentSplitLabel)}` : ""}</dd></div>`
        : "";
    const creditBalanceRow =
      isCredit && Number(receipt.credit_due) > 0
        ? `<div><dt>Balance due</dt><dd>KSh ${escapeHtml(
            money(receipt.credit_due)
          )}</dd></div>`
        : "";

    if (modalBody) {
      modalBody.innerHTML = `
<div class="shop-receipt-detail" data-detail-panel>
  <div class="shop-receipt-card shop-receipt-card--sheet">
    <div class="shop-receipt-sheet">
      <div class="shop-receipt-sheet-head">
        <p class="shop-receipt-sheet-brand">${escapeHtml(
          receipt.shop_name || "MY-SHOP"
        )} · ${escapeHtml(receipt.kind_label || "Receipt")}</p>
        <h3 class="shop-receipt-sheet-no">${escapeHtml(
          receipt.tally_code || receipt.receipt_number || "—"
        )}</h3>
        <div class="shop-receipt-summary-badges">
          <span class="shop-receipt-kind shop-receipt-kind--${escapeHtml(
            (receipt.kind || "").replace(/\s+/g, "_")
          )}">${escapeHtml(receipt.kind_label || "")}</span>
          <span class="shop-receipt-status ${statusClass(
            detailStatus
          )}">${escapeHtml(receipt.status_label || "")}</span>
        </div>
      </div>
      ${creditNoticeHtml}
      <dl class="shop-receipt-sheet-rows">
        <div><dt>Printed</dt><dd>${escapeHtml(
          receipt.created_label || "—"
        )}</dd></div>
        ${
          paidAtLabel
            ? `<div><dt>Paid</dt><dd>${escapeHtml(paidAtLabel)}</dd></div>`
            : ""
        }
        <div><dt>Served by</dt><dd>${escapeHtml(receipt.cashier || "—")}</dd></div>
        <div><dt>Client</dt><dd>${escapeHtml(clientLine || "Walk-in")}</dd></div>
        ${
          Array.isArray(receipt.role_checks) && receipt.role_checks.length
            ? `<div><dt>Checked by</dt><dd>${receipt.role_checks
                .map(
                  (check) =>
                    `${escapeHtml(check.label || check.role || "")}${
                      check.by ? ` (${escapeHtml(check.by)})` : ""
                    }`
                )
                .join(" · ")}</dd></div>`
            : ""
        }
        ${
          existingRef
            ? `<div><dt>Reference</dt><dd>${escapeHtml(existingRef)}</dd></div>`
            : ""
        }
      </dl>
      <div class="shop-receipt-sheet-sep" aria-hidden="true"></div>
      <div class="shop-receipt-sheet-lines-head" aria-hidden="true">
        <span>Item</span><span class="is-num">Qty</span><span class="is-num">Price</span><span class="is-num">Total</span>
      </div>
      ${
        lines.length
          ? `<ul class="shop-receipt-sheet-lines">${itemsHtml}</ul>`
          : `<p class="shop-receipt-muted">No line items on this receipt.</p>`
      }
      <dl class="shop-receipt-sheet-rows">
        <div><dt>Subtotal</dt><dd>KSh ${escapeHtml(money(receipt.subtotal))}</dd></div>
        ${
          Number(receipt.tax_amount) > 0
            ? `<div><dt>Tax (${escapeHtml(
                receipt.tax_percent
              )}%)</dt><dd>KSh ${escapeHtml(money(receipt.tax_amount))}</dd></div>`
            : ""
        }
        <div class="is-total"><dt>Total</dt><dd>KSh ${escapeHtml(
          money(receipt.total)
        )}</dd></div>
      </dl>
      ${
        paymentRow || creditBalanceRow || isCredit
          ? `<div class="shop-receipt-sheet-sep" aria-hidden="true"></div>
      <dl class="shop-receipt-sheet-rows">
        ${paymentRow}
        ${
          isCredit
            ? `<div><dt>Paid</dt><dd>KSh ${escapeHtml(
                money(receipt.amount_paid)
              )}</dd></div>`
            : ""
        }
        ${creditBalanceRow}
      </dl>`
          : ""
      }
    </div>
  </div>
</div>
${confirmPanelHtml}`;
    }
    refreshIcons();
    if (autoConfirmOnLoad) {
      autoConfirmOnLoad = false;
      if (receipt.can_confirm) setConfirmMode(true);
    }
  };

  const loadDetail = async (shopId, receiptId, source) => {
    if (!detailUrlTemplate || !shopId || !receiptId) return;
    const seq = ++detailSeq;
    currentShopId = shopId;
    if (modalTitle) modalTitle.textContent = "Receipt";
    if (modalActions) modalActions.hidden = true;
    if (modalBody) {
      modalBody.innerHTML = `<p class="shop-receipts-status">Loading receipt…</p>`;
    }
    openModal();
    try {
      const sourceKey = encodeURIComponent(source || "pos");
      const res = await fetch(
        `${urlFor(detailUrlTemplate, shopId, receiptId)}?source=${sourceKey}`,
        {
          headers: { Accept: "application/json" },
          credentials: "same-origin",
        }
      );
      const data = await res.json().catch(() => ({}));
      if (seq !== detailSeq) return;
      if (!res.ok || !data.ok) {
        if (modalBody) {
          modalBody.innerHTML = `<p class="shop-receipts-status is-error">${escapeHtml(
            data.error || "Could not load receipt."
          )}</p>`;
        }
        return;
      }
      renderDetail(data);
    } catch (_err) {
      if (seq !== detailSeq) return;
      if (modalBody) {
        modalBody.innerHTML = `<p class="shop-receipts-status is-error">Could not load receipt.</p>`;
      }
    }
  };

  const postReceiptStatus = async (row, status, extras = {}) => {
    const receiptId = Number(row.getAttribute("data-receipt-id") || 0);
    const shopId = Number(row.getAttribute("data-shop-id") || 0);
    const source = row.getAttribute("data-receipt-source") || "pos";
    if (!receiptId || !shopId || !setStatusUrlTemplate) {
      return { ok: false, error: "Missing receipt." };
    }
    if (source !== "pos") {
      return {
        ok: false,
        error: "Only sales receipts can change status here.",
      };
    }
    try {
      const body = new URLSearchParams();
      body.set("status", status);
      Object.entries(extras || {}).forEach(([key, value]) => {
        if (value === undefined || value === null || value === "") return;
        body.set(key, String(value));
      });
      const res = await fetch(urlFor(setStatusUrlTemplate, shopId, receiptId), {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
          "X-CSRFToken": getCsrf(),
        },
        credentials: "same-origin",
        body,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        return {
          ok: false,
          error: data.error || "Action failed.",
          number: row.getAttribute("data-receipt-number") || String(receiptId),
        };
      }
      return { ok: true };
    } catch (_err) {
      return {
        ok: false,
        error: "Action failed.",
        number: row.getAttribute("data-receipt-number") || String(receiptId),
      };
    }
  };

  const rowRequiresConfirmDetails = (row) =>
    row.getAttribute("data-require-confirm-details") === "1";

  const openConfirmWithDetails = (row) => {
    autoConfirmOnLoad = true;
    openRowDetail(row);
  };

  const runBulkAction = async (mode) => {
    if (busy) return;
    const selected = selectedRows();
    const status =
      mode === "confirm"
        ? "confirmed"
        : mode === "cancel"
          ? "cancelled"
          : "pending";
    const attr =
      mode === "confirm"
        ? "data-can-confirm"
        : mode === "cancel"
          ? "data-can-cancel"
          : "data-can-set-pending";
    const targets = selected.filter((row) => row.getAttribute(attr) === "1");
    if (!targets.length) return;

    if (mode === "confirm") {
      // Independent mode: a non-authority role's "confirm" is a per-role
      // check — no payment details, so it can run for every selected row.
      const checkOnly =
        targets[0].getAttribute("data-check-only") === "1";
      // Credits need an amount in the modal (full clear or partial confirmation).
      const creditTargets = checkOnly
        ? []
        : targets.filter(
            (row) => row.getAttribute("data-receipt-kind") === "credit"
          );
      if (creditTargets.length) {
        if (creditTargets.length === 1 && targets.length === 1) {
          openConfirmWithDetails(creditTargets[0]);
          return;
        }
        window.alert(
          "Credits need a confirm amount. Open each credit, enter the amount (full balance clears; less is a partial confirmation), then confirm it."
        );
        openConfirmWithDetails(creditTargets[0]);
        return;
      }
      // Always open the modal so payment time + reference can be entered
      // (required when compulsory is on; optional when off). Check-only
      // targets just record a role tick — no details to collect. Direct
      // confirm instead runs the shared in-place path, which still defers
      // to the modal for credits and compulsory-detail receipts.
      if (targets.length === 1 && !checkOnly) {
        if (directConfirm) {
          setActionBusy(true);
          try {
            await confirmRowInPlace(targets[0]);
          } finally {
            setActionBusy(false);
          }
          return;
        }
        openConfirmWithDetails(targets[0]);
        return;
      }
      const needsDetails = checkOnly
        ? []
        : targets.filter(rowRequiresConfirmDetails);
      if (needsDetails.length) {
        window.alert(
          "Compulsory details are enabled. Open each receipt, enter the payment date & time (plus the reference number for M-Pesa/Card payments), then confirm it."
        );
        openConfirmWithDetails(needsDetails[0]);
        return;
      }
      // Multiple optional confirms: allow silent bulk, or open first to enter details.
      const enterDetails =
        checkOnly ||
        window.confirm(
          `Confirm ${targets.length} receipts now?\n\nOK = confirm without reference/payment time\nCancel = open the first receipt to enter details`
        );
      if (!enterDetails) {
        openConfirmWithDetails(targets[0]);
        return;
      }
    }

    if (mode === "cancel") {
      const label =
        targets.length === 1
          ? targets[0].getAttribute("data-receipt-number") || "this receipt"
          : `${targets.length} receipts`;
      if (
        !window.confirm(
          `Set ${label} to cancelled? Remaining sale items will be restocked.`
        )
      ) {
        return;
      }
    }

    const label =
      mode === "confirm" ? "Confirm" : mode === "cancel" ? "Cancel" : "Pending";
    setActionBusy(true);
    const failures = [];
    for (const row of targets) {
      const result = await postReceiptStatus(row, status);
      if (!result.ok) {
        failures.push(
          `${result.number || "Receipt"}: ${result.error || "failed"}`
        );
      }
    }
    if (failures.length) {
      window.alert(`${label} finished with errors:\n${failures.join("\n")}`);
    }
    // Refresh the rows in place — no hard reload on the confirm-receipts
    // page. Embedded hosts (data-reload-on-change) still get a full reload
    // so their surrounding figures stay in sync.
    setActionBusy(false);
    clearSelection();
    afterMutation();
  };

  const openRowDetail = (row) => {
    const receiptId = Number(row.getAttribute("data-receipt-id") || 0);
    const shopId = Number(row.getAttribute("data-shop-id") || 0);
    const source = row.getAttribute("data-receipt-source") || "pos";
    if (!receiptId || !shopId) return;
    loadDetail(shopId, receiptId, source);
  };

  // --- Barcode scanning -------------------------------------------------
  // Receipts can print a Code128 barcode of the receipt number. A scanner
  // types the digits fast and ends with Enter — scans typed into the live
  // search box go through its Enter listener; the document-level buffer
  // below catches scans while focus sits outside inputs.
  const SCAN_KEY_GAP_MS = 80;
  const SCAN_MIN_LENGTH = 3;
  let scanBuffer = "";
  let scanLastKeyAt = 0;
  let scanBusy = false;

  const scanFeedback = (text, tone = "success") => {
    if (typeof window.showWorkspaceToast === "function") {
      window.showWorkspaceToast(text, tone);
      return;
    }
    if (footnote) footnote.textContent = text;
  };

  const rowForReceiptNumber = (code) => {
    const needle = String(code || "").trim().toLowerCase();
    if (!needle) return null;
    const matches = allRows().filter((row) => {
      const shown = (row.getAttribute("data-receipt-number") || "")
        .trim()
        .toLowerCase();
      if (shown === needle) return true;
      // The barcode carries the raw receipt number while the row may show a
      // tally code — the raw number is the first token of data-search-text.
      return (row.getAttribute("data-search-text") || "")
        .toLowerCase()
        .split(/\s+/)
        .includes(needle);
    });
    if (!matches.length) return null;
    // Numbers can repeat across shops — prefer the row that can still be
    // confirmed over an already-done one.
    return (
      matches.find((row) => row.getAttribute("data-can-confirm") === "1") ||
      matches[0]
    );
  };

  const confirmMethodOptions = (receipt = {}) => {
    const enabled = (
      Array.isArray(receipt.payment_methods) && receipt.payment_methods.length
        ? receipt.payment_methods
        : ["cash", "mpesa", "both"]
    )
      .map((method) => String(method || "").trim().toLowerCase())
      .filter((method) => CONFIRM_METHOD_CHANNELS[method]);
    // Credits only offer single-channel methods — the same rule the modal's
    // "Paid by" select applies.
    const options = isCreditReceipt(receipt)
      ? enabled.filter((method) => confirmMethodChannels(method).length === 1)
      : enabled;
    const recorded = String(receipt.payment_method || "").trim().toLowerCase();
    if (
      recorded &&
      CONFIRM_METHOD_CHANNELS[recorded] &&
      !options.includes(recorded)
    ) {
      options.push(recorded);
    }
    return options;
  };

  const fetchReceiptDetailPayload = async (row) => {
    const receiptId = Number(row.getAttribute("data-receipt-id") || 0);
    const shopId = Number(row.getAttribute("data-shop-id") || 0);
    const source = row.getAttribute("data-receipt-source") || "pos";
    if (!receiptId || !shopId || !detailUrlTemplate) return null;
    try {
      const res = await fetch(
        `${urlFor(detailUrlTemplate, shopId, receiptId)}?source=${encodeURIComponent(
          source
        )}`,
        {
          headers: { Accept: "application/json" },
          credentials: "same-origin",
        }
      );
      const data = await res.json().catch(() => ({}));
      return res.ok && data.ok ? data : null;
    } catch (_err) {
      return null;
    }
  };

  const silentConfirmRow = async (row, { paymentMethod = "" } = {}) => {
    const result = await postReceiptStatus(row, "confirmed", {
      payment_method: paymentMethod,
    });
    if (!result.ok) {
      window.alert(result.error || "Could not confirm the receipt.");
      openConfirmWithDetails(row);
      return false;
    }
    if (reloadOnChange) {
      window.location.reload();
      return true;
    }
    await loadRows();
    scanFeedback(
      `Receipt ${row.getAttribute("data-receipt-number") || ""} confirmed.`
    );
    return true;
  };

  // Confirm a row in place (no modal) when nothing extra is needed —
  // shared by barcode scans and, in direct-confirm mode, the selected-rows
  // "Set confirmed" action.
  const confirmRowInPlace = async (row) => {
    const checkOnly = row.getAttribute("data-check-only") === "1";
    const credit = (row.getAttribute("data-receipt-kind") || "") === "credit";
    // Credits and compulsory-detail receipts always need the modal — the
    // same cases bulk confirm defers to openConfirmWithDetails.
    if (!checkOnly && (credit || rowRequiresConfirmDetails(row))) {
      openConfirmWithDetails(row);
      return;
    }
    if (checkOnly) {
      // Independent mode: confirming only records this role's check — no
      // payment details to collect, same as the bulk confirm path.
      await silentConfirmRow(row);
      return;
    }
    const detail = await fetchReceiptDetailPayload(row);
    const options = confirmMethodOptions(detail?.receipt || {});
    // Exactly one payment method → confirm in place. More than one → open
    // the confirm modal so the cashier picks how it was paid — unless
    // direct confirm is on, which keeps the receipt's recorded method.
    if (options.length === 1) {
      await silentConfirmRow(row, { paymentMethod: options[0] });
      return;
    }
    if (directConfirm) {
      await silentConfirmRow(row);
      return;
    }
    openConfirmWithDetails(row);
  };

  // Row click/Enter always opens the review popup — a receipt is only
  // confirmed by ticking its checkbox and hitting "Set confirmed" on the
  // selected-rows icon (or via the modal's own confirm flow), never by an
  // accidental row click.
  const activateRow = (row) => {
    openRowDetail(row);
  };

  const handleScannedCode = async (code) => {
    const number = String(code || "").trim();
    if (!number || scanBusy || busy) return;
    const row = rowForReceiptNumber(number);
    if (!row) {
      scanFeedback(`No receipt ${number} in this list.`, "warning");
      if (liveSearch) {
        liveSearch.value = number;
        filterRows();
      }
      return;
    }
    if (row.getAttribute("data-can-confirm") !== "1") {
      openRowDetail(row);
      return;
    }
    scanBusy = true;
    try {
      await confirmRowInPlace(row);
    } finally {
      scanBusy = false;
    }
  };

  card?.addEventListener("click", (event) => {
    const row = event.target.closest(".ax-receipt-row[data-receipt-id]");
    if (!row || !card.contains(row)) return;
    if (event.target.closest(".ax-col-select, .ax-select-row, input")) return;
    activateRow(row);
  });

  card?.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const row = event.target.closest(".ax-receipt-row[data-receipt-id]");
    if (!row || !card.contains(row)) return;
    if (event.target.closest("input, label")) return;
    event.preventDefault();
    activateRow(row);
  });

  card?.addEventListener("change", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement)) return;

    if (target.matches("[data-ax-confirm-select-all]")) {
      const checked = target.checked;
      visibleActionableRows().forEach((row) => {
        const input = rowCheckbox(row);
        if (input) input.checked = checked;
      });
      syncSelectionBar();
      if (checked) {
        resetLiveSearchForNext({ focus: true });
      } else {
        filterRows();
      }
      return;
    }

    if (target.matches("[data-ax-confirm-select-row]")) {
      // Keep the row in place so consecutive checks don't jump the list.
      syncSelectionBar();
      if (liveSearch?.value) {
        resetLiveSearchForNext({ focus: false });
      }
    }
  });

  liveSearch?.addEventListener("input", () => {
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(filterRows, 120);
  });
  liveSearch?.addEventListener("search", filterRows);
  liveSearch?.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    // A scan (or a fully typed number) that exactly matches a row goes
    // straight to confirming it instead of just ticking the checkbox.
    const typed = (liveSearch.value || "").trim();
    const scannedRow = typed ? rowForReceiptNumber(typed) : null;
    if (scannedRow) {
      clearLiveSearch({ focus: true });
      handleScannedCode(typed);
      return;
    }
    const match = pickBestSearchMatch();
    if (!match) return;
    selectRow(match, { clearSearch: true });
  });

  const onCartPointerDown = (event) => {
    if (!selectBar || !cartToggle || event.button != null && event.button !== 0) {
      return;
    }
    if (event.target.closest("[data-ax-confirm-cart-panel]")) return;
    const rect = selectBar.getBoundingClientRect();
    cartMoved = false;
    cartDrag = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      originLeft: rect.left,
      originTop: rect.top,
    };
    try {
      cartToggle.setPointerCapture(event.pointerId);
    } catch (_err) {
      /* older browsers */
    }
  };

  const onCartPointerMove = (event) => {
    if (!cartDrag || event.pointerId !== cartDrag.pointerId || !selectBar) return;
    const dx = event.clientX - cartDrag.startX;
    const dy = event.clientY - cartDrag.startY;
    if (!cartMoved && Math.hypot(dx, dy) < CART_DRAG_THRESHOLD) return;
    cartMoved = true;
    selectBar.classList.add("is-dragging");
    setCartOpen(false);
    applyCartPosition(cartDrag.originLeft + dx, cartDrag.originTop + dy);
    event.preventDefault();
  };

  const onCartPointerUp = (event) => {
    if (!cartDrag || event.pointerId !== cartDrag.pointerId) return;
    const wasDrag = cartMoved;
    cartDrag = null;
    if (selectBar) selectBar.classList.remove("is-dragging");
    try {
      cartToggle?.releasePointerCapture(event.pointerId);
    } catch (_err) {
      /* ignore */
    }
    if (wasDrag) {
      const rect = selectBar?.getBoundingClientRect();
      if (rect) applyCartPosition(rect.left, rect.top, { persist: true });
      return;
    }
    if (!selectedRows().length) return;
    const open = cartToggle?.getAttribute("aria-expanded") !== "true";
    setCartOpen(open);
    refreshIcons();
  };

  cartToggle?.addEventListener("pointerdown", onCartPointerDown);
  cartToggle?.addEventListener("pointermove", onCartPointerMove);
  cartToggle?.addEventListener("pointerup", onCartPointerUp);
  cartToggle?.addEventListener("pointercancel", onCartPointerUp);
  cartToggle?.addEventListener("click", (event) => {
    // pointerup already handles open/close; block native click after drag.
    if (cartMoved) {
      event.preventDefault();
      event.stopPropagation();
    }
  });

  window.addEventListener("resize", keepCartInViewport);

  cartClose?.addEventListener("click", () => {
    setCartOpen(false);
  });

  clearSelectedBtn?.addEventListener("click", () => {
    if (busy) return;
    clearSelection();
    filterRows();
  });

  confirmSelectedBtn?.addEventListener("click", () => {
    runBulkAction("confirm");
  });

  cancelSelectedBtn?.addEventListener("click", () => {
    runBulkAction("cancel");
  });

  pendingSelectedBtn?.addEventListener("click", () => {
    runBulkAction("pending");
  });

  modal
    ?.querySelectorAll("[data-confirm-receipt-modal-close]")
    .forEach((el) => el.addEventListener("click", closeModal));

  modalBody?.addEventListener("change", (event) => {
    const target = event.target;
    if (target?.matches?.("[data-confirm-receipt-kind]")) {
      syncConfirmKindFields();
      syncSubmitConfirm();
      return;
    }
    if (target?.matches?.("[data-confirm-payment-method]")) {
      syncConfirmPaymentSplit();
      syncConfirmRefField();
      syncSubmitConfirm();
      return;
    }
    if (
      target?.matches?.(
        "[data-confirm-payment-date], [data-confirm-payment-time], [data-confirm-mpesa-ref], [data-confirm-credit-amount], [data-confirm-client-name], [data-confirm-client-phone], [data-confirm-credit-due]"
      )
    ) {
      syncSubmitConfirm();
    }
  });

  modalBody?.addEventListener("input", (event) => {
    const target = event.target;
    if (
      target?.matches?.(
        "[data-confirm-cash-amount], [data-confirm-mpesa-amount], [data-confirm-card-amount], [data-confirm-till-amount]"
      )
    ) {
      autoBalanceSplit(target);
      syncSubmitConfirm();
      return;
    }
    if (target?.matches?.("[data-confirm-login-code]")) {
      confirmVerified = false;
      scheduleVerify();
      syncSubmitConfirm();
      return;
    }
    if (
      target?.matches?.(
        "[data-confirm-payment-date], [data-confirm-payment-time], [data-confirm-mpesa-ref], [data-confirm-credit-amount], [data-confirm-client-name], [data-confirm-client-phone], [data-confirm-credit-due]"
      )
    ) {
      syncSubmitConfirm();
    }
  });

  const submitUncheck = async () => {
    if (!currentDetail?.receipt?.id || !uncheckUrlTemplate || !currentShopId) {
      return;
    }
    const code = (
      modalBody?.querySelector("[data-confirm-login-code]")?.value || ""
    ).trim();
    setActionBusy(true);
    try {
      const res = await fetch(
        urlFor(uncheckUrlTemplate, currentShopId, currentDetail.receipt.id),
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Accept: "application/json",
            "X-CSRFToken": getCsrf(),
          },
          credentials: "same-origin",
          body: JSON.stringify({ login_code: code }),
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        setConfirmStatus(data.error || "Could not remove the check.", {
          error: true,
        });
        setActionBusy(false);
        syncSubmitConfirm();
        return;
      }
      uncheckMode = false;
      closeModal();
      afterMutation();
    } catch (_err) {
      setConfirmStatus("Could not remove the check.", { error: true });
      setActionBusy(false);
      syncSubmitConfirm();
    }
  };

  const submitConfirm = async () => {
    if (!currentDetail?.receipt?.id || !currentShopId) {
      return;
    }
    if (!directConfirm && !confirmUrlTemplate) {
      return;
    }
    if (uncheckMode) {
      await submitUncheck();
      return;
    }
    const code = (
      modalBody?.querySelector("[data-confirm-login-code]")?.value || ""
    ).trim();
    if (currentDetail?.receipt?.check_only) {
      if (directConfirm && setStatusUrlTemplate) {
        // Direct mode: no staff code — the check lands on the viewing
        // profile's own role (same as a ticked bulk confirm).
        setActionBusy(true);
        try {
          const res = await fetch(
            urlFor(
              setStatusUrlTemplate,
              currentShopId,
              currentDetail.receipt.id
            ),
            {
              method: "POST",
              headers: {
                Accept: "application/json",
                "Content-Type":
                  "application/x-www-form-urlencoded;charset=UTF-8",
                "X-CSRFToken": getCsrf(),
              },
              credentials: "same-origin",
              body: new URLSearchParams({ status: "confirmed" }),
            }
          );
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) {
            setConfirmStatus(data.error || "Could not record the check.", {
              error: true,
            });
            setActionBusy(false);
            syncSubmitConfirm();
            return;
          }
          closeModal();
          afterMutation();
        } catch (_err) {
          setConfirmStatus("Could not record the check.", { error: true });
          setActionBusy(false);
          syncSubmitConfirm();
        }
        return;
      }
      // Check-only: the staff code is the whole payload — the server records
      // this role's tick; a finaliser still flips the real status later.
      setActionBusy(true);
      try {
        const res = await fetch(
          urlFor(confirmUrlTemplate, currentShopId, currentDetail.receipt.id),
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              Accept: "application/json",
              "X-CSRFToken": getCsrf(),
            },
            credentials: "same-origin",
            body: JSON.stringify({ login_code: code }),
          }
        );
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) {
          setConfirmStatus(data.error || "Could not record the check.", {
            error: true,
          });
          setActionBusy(false);
          syncSubmitConfirm();
          return;
        }
        closeModal();
        afterMutation();
      } catch (_err) {
        setConfirmStatus("Could not record the check.", { error: true });
        setActionBusy(false);
        syncSubmitConfirm();
      }
      return;
    }
    const {
      paymentAt,
      ref,
      amount,
      existingRef,
      requireDetails,
      credit,
      due,
      method,
      targetKind,
      creditDue,
      kindChanged,
      clientName,
      clientPhone,
      cashAmount,
      mpesaAmount,
      cardAmount,
      tillAmount,
      refApplies,
    } = confirmFieldValues();
    const receipt = currentDetail?.receipt || {};
    const saleConvert = kindChanged && targetKind === "sale";
    if (confirmMethodRequired() && !method) {
      setConfirmStatus("Select how the receipt was paid before confirming.", {
        error: true,
      });
      modalBody?.querySelector("[data-confirm-payment-method]")?.focus();
      syncSubmitConfirm();
      return;
    }
    if (kindChanged) {
      const clientRules = confirmClientRules();
      if (clientRules.nameRequired && !clientName) {
        setConfirmStatus("Enter the client full name before completing.", {
          error: true,
        });
        modalBody?.querySelector("[data-confirm-client-name]")?.focus();
        syncSubmitConfirm();
        return;
      }
      if (clientRules.phoneRequired && !clientPhone) {
        setConfirmStatus("Enter the client phone number before completing.", {
          error: true,
        });
        modalBody?.querySelector("[data-confirm-client-phone]")?.focus();
        syncSubmitConfirm();
        return;
      }
      if (clientRules.pairRequired && !clientName && !clientPhone) {
        setConfirmStatus(
          "Enter a client name, a phone number, or both for credit and quotation.",
          { error: true }
        );
        modalBody?.querySelector("[data-confirm-client-name]")?.focus();
        syncSubmitConfirm();
        return;
      }
    }
    if (requireDetails && (!kindChanged || saleConvert)) {
      if (refApplies && !ref && !existingRef) {
        setConfirmStatus(
          "Enter the reference number before confirming this receipt.",
          { error: true }
        );
        modalBody?.querySelector("[data-confirm-mpesa-ref]")?.focus();
        syncSubmitConfirm();
        return;
      }
      if (!paymentAt) {
        const { paymentDate } = confirmFieldValues();
        setConfirmStatus(
          "Enter the payment date and time before confirming.",
          { error: true }
        );
        modalBody
          ?.querySelector(
            !paymentDate
              ? "[data-confirm-payment-date]"
              : "[data-confirm-payment-time]"
          )
          ?.focus();
        syncSubmitConfirm();
        return;
      }
    }
    if (credit && !kindChanged && due > 0) {
      const n = Number(amount);
      if (!amount || !Number.isFinite(n) || n <= 0) {
        setConfirmStatus("Enter the amount to confirm for this credit.", {
          error: true,
        });
        modalBody?.querySelector("[data-confirm-credit-amount]")?.focus();
        syncSubmitConfirm();
        return;
      }
      if (n > due + 0.0001) {
        setConfirmStatus(
          `Confirm amount cannot exceed the balance due (KSh ${money(due)}).`,
          { error: true }
        );
        modalBody?.querySelector("[data-confirm-credit-amount]")?.focus();
        syncSubmitConfirm();
        return;
      }
    }
    const methodChannels = confirmMethodChannels(method);
    if (!credit && (!kindChanged || saleConvert) && methodChannels.length > 1) {
      const parts = {
        cash: Number(cashAmount),
        mpesa: Number(mpesaAmount),
        card: Number(cardAmount),
        till: Number(tillAmount),
      };
      const total = confirmReceiptTotal();
      const labels = methodChannels
        .map((channel) => CONFIRM_CHANNEL_LABELS[channel])
        .join(" + ");
      const invalid = methodChannels.some(
        (channel) => !Number.isFinite(parts[channel]) || parts[channel] < 0
      );
      if (invalid) {
        setConfirmStatus(`Enter how much was paid by ${labels}.`, {
          error: true,
        });
        modalBody
          ?.querySelector(
            `[data-confirm-${methodChannels[0]}-amount]`
          )
          ?.focus();
        syncSubmitConfirm();
        return;
      }
      const paidSum = methodChannels.reduce(
        (sum, channel) => sum + parts[channel],
        0
      );
      if (Math.abs(round2(paidSum) - round2(total)) > 0.009) {
        setConfirmStatus(
          `${labels} must add up to the receipt total (KSh ${total.toFixed(2)}).`,
          { error: true }
        );
        modalBody
          ?.querySelector(
            `[data-confirm-${methodChannels[0]}-amount]`
          )
          ?.focus();
        syncSubmitConfirm();
        return;
      }
    }
    if (confirmCodeRequired() && (!confirmVerified || code.length !== 6)) {
      syncSubmitConfirm();
      return;
    }
    if (kindChanged) {
      const KIND_ACTIONS = {
        sale: "convert it to a confirmed sale with the payment entered",
        credit: "convert it to an open credit awaiting payment",
        gift: "convert it to a confirmed gift (free issue)",
        quotation:
          "convert it to a quotation — the items return to stock",
      };
      const action =
        KIND_ACTIONS[targetKind] || `change its type to ${targetKind}`;
      if (
        !window.confirm(
          `Change ${receipt.receipt_number || "this receipt"}: ${action}.\n\nContinue?`
        )
      ) {
        syncSubmitConfirm();
        return;
      }
    } else if (credit) {
      const n = Number(amount);
      const full = !(due > 0) || (Number.isFinite(n) && n >= due - 0.0001);
      const notice = full
        ? "This will clear the credit fully and convert it to a confirmed sale."
        : "This will record a partial confirmation for the amount entered.";
      if (!window.confirm(`${notice}\n\nContinue?`)) {
        syncSubmitConfirm();
        return;
      }
    }
    if (submitConfirmBtn) submitConfirmBtn.disabled = true;
    setConfirmStatus("Confirming receipt…");
    try {
      const body = {
        mpesa_receipt_number: refApplies ? ref : "",
        payment_at: paymentAt,
      };
      if (kindChanged) {
        body.receipt_kind = targetKind;
        body.client_name = clientName;
        body.client_phone = clientPhone;
        if (targetKind === "credit" && creditDue) {
          body.credit_due_date = creditDue;
        }
        if (saleConvert && method) {
          body.payment_method = method;
          if (methodChannels.includes("cash")) body.cash_amount = cashAmount;
          if (methodChannels.includes("mpesa")) {
            body.mpesa_amount = mpesaAmount;
          }
          if (methodChannels.includes("card")) body.card_amount = cardAmount;
          if (methodChannels.includes("till")) body.till_amount = tillAmount;
        }
      } else if (credit) {
        body.amount = amount;
        body.payment_method = ref || existingRef ? "mpesa" : "cash";
      } else if (method) {
        body.payment_method = method;
        if (methodChannels.includes("cash")) body.cash_amount = cashAmount;
        if (methodChannels.includes("mpesa")) body.mpesa_amount = mpesaAmount;
        if (methodChannels.includes("card")) body.card_amount = cardAmount;
        if (methodChannels.includes("till")) body.till_amount = tillAmount;
      }
      // Direct mode posts the same fields to the set-status endpoint — no
      // staff code; the viewing profile authorises the confirm. Kind
      // changes keep the coded endpoint (a different elevated permission).
      const directPost =
        directConfirm && !kindChanged && Boolean(setStatusUrlTemplate);
      let res;
      if (directPost) {
        const params = new URLSearchParams();
        params.set("status", "confirmed");
        Object.entries(body).forEach(([key, value]) => {
          if (value === undefined || value === null || value === "") return;
          params.set(key, String(value));
        });
        res = await fetch(
          urlFor(
            setStatusUrlTemplate,
            currentShopId,
            currentDetail.receipt.id
          ),
          {
            method: "POST",
            headers: {
              Accept: "application/json",
              "Content-Type":
                "application/x-www-form-urlencoded;charset=UTF-8",
              "X-CSRFToken": getCsrf(),
            },
            credentials: "same-origin",
            body: params,
          }
        );
      } else {
        body.login_code = code;
        res = await fetch(
          urlFor(confirmUrlTemplate, currentShopId, currentDetail.receipt.id),
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              Accept: "application/json",
              "X-CSRFToken": getCsrf(),
            },
            credentials: "same-origin",
            body: JSON.stringify(body),
          }
        );
      }
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        setConfirmStatus(data.error || "Confirm failed.", { error: true });
        syncSubmitConfirm();
        return;
      }
      closeModal();
      afterMutation();
    } catch (_err) {
      setConfirmStatus("Confirm failed.", { error: true });
      syncSubmitConfirm();
    }
  };

  const submitModalStatus = async (status) => {
    if (busy || !currentDetail?.receipt?.id || !currentShopId) return;
    if (!setStatusUrlTemplate) return;
    if ((currentDetail?.receipt?.source || "pos") !== "pos") {
      window.alert("Only sales receipts can change status here.");
      return;
    }
    if (status === "cancelled") {
      const number = currentDetail?.receipt?.receipt_number || "this receipt";
      if (
        !window.confirm(
          `Cancel ${number}? Sale and credit items will be restocked.`
        )
      ) {
        return;
      }
    }
    setActionBusy(true);
    try {
      const body = new URLSearchParams();
      body.set("status", status);
      const res = await fetch(
        urlFor(setStatusUrlTemplate, currentShopId, currentDetail.receipt.id),
        {
          method: "POST",
          headers: {
            Accept: "application/json",
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "X-CSRFToken": getCsrf(),
          },
          credentials: "same-origin",
          body,
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        window.alert(data.error || "Could not update receipt status.");
        setActionBusy(false);
        return;
      }
      renderDetail(data);
      afterMutation();
    } catch (_err) {
      window.alert("Could not update receipt status.");
    }
    setActionBusy(false);
  };

  startConfirmBtn?.addEventListener("click", () => setConfirmMode(true));
  cancelConfirmBtn?.addEventListener("click", () => {
    uncheckMode = false;
    setConfirmMode(false);
  });
  uncheckBtn?.addEventListener("click", () => {
    uncheckMode = true;
    setConfirmMode(true);
  });
  submitConfirmBtn?.addEventListener("click", submitConfirm);
  setPendingBtn?.addEventListener("click", () => submitModalStatus("pending"));
  setCancelledBtn?.addEventListener("click", () =>
    submitModalStatus("cancelled")
  );

  // HID barcode scanners burst the digits then send Enter. Capture phase so
  // the scan wins over the row's own Enter handler (open detail) — buffered
  // only while focus is outside editable fields.
  document.addEventListener(
    "keydown",
    (event) => {
      if (event.defaultPrevented || busy || scanBusy) return;
      if (modal && !modal.hidden) {
        scanBuffer = "";
        return;
      }
      const target = event.target;
      if (target instanceof HTMLElement) {
        if (target === liveSearch) return;
        if (
          target.isContentEditable ||
          ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)
        ) {
          scanBuffer = "";
          return;
        }
      }
      if (event.key === "Enter") {
        const code = scanBuffer;
        scanBuffer = "";
        if (code.length >= SCAN_MIN_LENGTH) {
          event.preventDefault();
          event.stopPropagation();
          handleScannedCode(code);
        }
        return;
      }
      if (
        event.key.length !== 1 ||
        event.ctrlKey ||
        event.metaKey ||
        event.altKey
      ) {
        return;
      }
      const now = Date.now();
      if (now - scanLastKeyAt > SCAN_KEY_GAP_MS) {
        scanBuffer = "";
      }
      scanLastKeyAt = now;
      scanBuffer += event.key;
      if (scanBuffer.length > 64) {
        scanBuffer = scanBuffer.slice(-64);
      }
    },
    true
  );

  // The row list is a snapshot — receipts confirmed/settled on another tab,
  // device, or the shop floor leave stale status pills here until the next
  // local mutation. Re-fetch the rows whenever the tab becomes visible so
  // the list catches up without a hard refresh.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible" || busy || scanBusy) return;
    if (modal && !modal.hidden) return;
    loadRows();
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (modal && !modal.hidden) {
      closeModal();
      return;
    }
    if (selectBar && !selectBar.hidden && selectBar.classList.contains("is-open")) {
      setCartOpen(false);
    }
  });

  if (asyncRows) {
    loadRows();
  } else {
    syncSelectionBar();
  }
})();
