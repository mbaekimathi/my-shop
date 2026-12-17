(() => {
  const root = document.querySelector("[data-msg-compose]");
  if (!root) return;

  const form = root.querySelector("[data-draft-form]");
  if (!form) return;

  const body = form.querySelector("[data-msg-body]");
  const link = form.querySelector("[data-msg-link]");
  const triggerSel = form.querySelector('select[name="trigger"]');
  const statusSel = form.querySelector('select[name="status"]');
  const amountInput = form.querySelector('input[name="delay_amount"]');
  const unitSel = form.querySelector('select[name="delay_unit"]');

  const preview = root.querySelector("[data-msg-preview]");
  const pvBody = preview?.querySelector("[data-pv-body]");
  const pvLink = preview?.querySelector("[data-pv-link]");
  const pvMeta = preview?.querySelector("[data-pv-meta]");

  const sample = {
    first_name: "Kim",
    full_name: "Kim Otieno",
    shop_name: preview?.dataset.sampleShop || "MY-SHOP",
    total: "KSh 400.00",
    balance: "KSh 400.00",
    receipt_number: "SL-0001",
    due_date: "in 30 days",
    follow_up_date: "15 Dec 2026",
    previous_follow_up: "11 Nov 2026",
    account_link: "https://myshop.example/credit-note/AbC123",
    trade_link: "https://myshop.example/trades/TdE901",
    receipt_link: "https://myshop.example/receipt/XyZ456",
    quotation_link: "https://myshop.example/quotation/QrT789",
    location: "Ongata Rongai, Kenya",
    rider_name: "Ride A",
    receiver_name: "Kim Otieno",
  };

  function timingValue() {
    return (
      form.querySelector('input[name="send_timing"]:checked')?.value || "now"
    );
  }

  function syncTiming() {
    const later = timingValue() === "later";
    root
      .querySelectorAll("[data-delay-fields] input, [data-delay-fields] select")
      .forEach((el) => {
        el.disabled = !later;
      });
    root.querySelectorAll(".msg-pill").forEach((pill) => {
      const input = pill.querySelector('input[name="send_timing"]');
      pill.classList.toggle("is-active", !!(input && input.checked));
    });
  }

  function recipientValue() {
    return (
      form.querySelector('input[name="recipient_mode"]:checked')?.value ||
      "party"
    );
  }

  function syncRecipients() {
    const staff = recipientValue() === "staff";
    const picker = root.querySelector("[data-recipient-picker]");
    if (picker) {
      picker.classList.toggle("is-disabled", !staff);
      picker.querySelectorAll('input[name="recipient_id"]').forEach((el) => {
        el.disabled = !staff;
      });
    }
    root.querySelectorAll(".msg-pill").forEach((pill) => {
      const input = pill.querySelector('input[name="recipient_mode"]');
      if (input) pill.classList.toggle("is-active", input.checked);
    });
  }

  function renderPreview() {
    if (!pvBody) return;
    let text = (body.value || "").trim();
    if (!text) text = "Write a message to see a preview…";
    Object.entries(sample).forEach(([key, value]) => {
      text = text.split(`{${key}}`).join(value);
    });
    pvBody.textContent = text;

    let url = (link?.value || "").trim();
    Object.entries(sample).forEach(([key, value]) => {
      url = url.split(`{${key}}`).join(value);
    });
    if (pvLink) {
      if (url) {
        pvLink.textContent = url;
        pvLink.href = /^https?:\/\//i.test(url) ? url : `https://${url}`;
        pvLink.hidden = false;
      } else {
        pvLink.hidden = true;
      }
    }

    if (pvMeta) {
      const triggerLabel =
        triggerSel?.selectedOptions[0]?.textContent?.trim().toLowerCase() ||
        "event";
      let when;
      if (timingValue() === "later" && amountInput?.value) {
        const unit =
          unitSel?.selectedOptions[0]?.textContent?.trim().toLowerCase() ||
          "minutes";
        when = `sends ${amountInput.value} ${unit} after a ${triggerLabel}`;
      } else {
        when = `sends right after a ${triggerLabel}`;
      }
      const status =
        statusSel?.value === "active" ? "Active" : "Draft — won’t send";
      pvMeta.textContent = `${status} · ${when}`;
    }
  }

  root.querySelectorAll("[data-insert]").forEach((chip) => {
    chip.addEventListener("click", () => {
      const token = chip.dataset.insert;
      const start = body.selectionStart ?? body.value.length;
      const end = body.selectionEnd ?? start;
      body.value = body.value.slice(0, start) + token + body.value.slice(end);
      body.focus();
      body.selectionStart = body.selectionEnd = start + token.length;
      renderPreview();
    });
  });

  root.querySelectorAll("[data-link-insert]").forEach((chip) => {
    chip.addEventListener("click", () => {
      if (!link) return;
      link.value = chip.dataset.linkInsert;
      link.focus();
      renderPreview();
    });
  });

  form.addEventListener("input", renderPreview);
  form.addEventListener("change", () => {
    syncTiming();
    syncRecipients();
    renderPreview();
  });
  syncTiming();
  syncRecipients();
  renderPreview();
})();

// One-off "Send to a group" composer on the same page.
(() => {
  const root = document.querySelector("[data-group-compose]");
  if (!root) return;

  const form = root.querySelector("[data-group-form]");
  if (!form) return;

  const body = form.querySelector("[data-group-body]");
  const audienceSel = form.querySelector('select[name="audience_type"]');
  const paymentField = form.querySelector("[data-group-payment]");
  const statusSel = form.querySelector('select[name="send_status"]');
  const channelSel = form.querySelector('select[name="channel"]');

  const preview = root.querySelector("[data-group-preview]");
  const pvBody = preview?.querySelector("[data-pv-body]");
  const pvMeta = preview?.querySelector("[data-pv-meta]");
  const submitBtn = form.querySelector("[data-group-submit]");
  const paymentSel = paymentField?.querySelector(
    'select[name="payment_status"]'
  );
  const dateFrom = form.querySelector('input[name="date_from"]');
  const dateTo = form.querySelector('input[name="date_to"]');
  const countEl = root.querySelector("[data-group-count]");
  const downloadLink = root.querySelector("[data-group-download]");
  const shareLink = root.querySelector("[data-share-wa]");

  const sample = {
    first_name: "Kim",
    last_name: "Otieno",
    full_name: "Kim Otieno",
    last_product: "Sugar 2kg",
    last_purchase_date: "12 Dec 2026",
    lifetime_spend: "4,200.00",
    balance: "1,350.00",
    account_link: "https://myshop.example/credit-note/AbCdEf9",
  };

  const defaultsEl = document.getElementById("group-default-bodies");
  let defaultBodies = {};
  try {
    defaultBodies = JSON.parse(defaultsEl?.textContent || "{}") || {};
  } catch (_err) {
    defaultBodies = {};
  }
  let lastAudience = null;

  function syncAudience() {
    const aud = audienceSel?.value || "";
    const credit = aud === "credit";
    if (paymentField) {
      paymentField.style.display = credit ? "" : "none";
      paymentField.querySelectorAll("select").forEach((el) => {
        el.disabled = !credit;
      });
    }
    if (body && aud !== lastAudience) {
      const current = (body.value || "").trim();
      const previous = (defaultBodies[lastAudience] || "").trim();
      if (!current || current === previous) {
        body.value = defaultBodies[aud] || "";
      }
      lastAudience = aud;
    }
  }

  function filterParams() {
    const params = new URLSearchParams();
    params.set("audience_type", audienceSel?.value || "");
    if (paymentSel && !paymentSel.disabled && paymentSel.value) {
      params.set("payment_status", paymentSel.value);
    }
    if (dateFrom?.value) params.set("date_from", dateFrom.value);
    if (dateTo?.value) params.set("date_to", dateTo.value);
    return params.toString();
  }

  function groupLabel() {
    return (
      audienceSel?.selectedOptions[0]?.textContent?.trim() || "Clients"
    );
  }

  let lastCountText = "";

  function syncShareLinks() {
    const params = new URLSearchParams(filterParams());
    const ids = selectedIds();
    if (ids.length) params.set("client_ids", ids.join(","));
    const query = params.toString();
    const pdfUrl = `${window.location.pathname}?group_pdf=1&${query}`;
    if (downloadLink) downloadLink.href = pdfUrl;
    if (shareLink) {
      shareLink.setAttribute("data-pdf-url", pdfUrl);
      shareLink.setAttribute(
        "data-file-name",
        `client-list-${audienceSel?.value || "clients"}.pdf`
      );
      const text = lastCountText
        ? `${groupLabel()} — ${lastCountText}`
        : `${groupLabel()} client list`;
      shareLink.setAttribute("data-share-text", text);
      shareLink.setAttribute("data-share-title", `${groupLabel()} list`);
      shareLink.setAttribute(
        "href",
        `https://wa.me/?text=${encodeURIComponent(text)}`
      );
    }
  }

  const listEl = root.querySelector("[data-group-list]");
  const selectBar = root.querySelector("[data-group-selectbar]");
  const selectAllBox = root.querySelector("[data-group-selectall]");
  const selCountEl = root.querySelector("[data-group-selcount]");
  let lastRecipients = [];
  let baseCountText = "";

  function money(value) {
    return Number(value || 0).toLocaleString("en-US", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
  }

  function checkedBoxes() {
    return Array.from(
      listEl?.querySelectorAll('input[name="client_ids"]:checked') || []
    );
  }

  function selectedIds() {
    const all = listEl?.querySelectorAll('input[name="client_ids"]') || [];
    const checked = checkedBoxes();
    // Treat "everything ticked" as no explicit selection so the send follows
    // the live filters rather than a frozen id list.
    return all.length && checked.length < all.length
      ? checked.map((el) => el.value)
      : [];
  }

  function syncSelection() {
    const all =
      listEl?.querySelectorAll('input[name="client_ids"]') || [];
    const checked = checkedBoxes();
    const total = all.length;
    if (selectAllBox) {
      selectAllBox.checked = total > 0 && checked.length === total;
      selectAllBox.indeterminate =
        checked.length > 0 && checked.length < total;
    }
    if (selCountEl) {
      selCountEl.textContent = total
        ? `${checked.length} of ${total} selected`
        : "";
    }
    if (countEl && baseCountText) {
      if (total && checked.length < total) {
        const credit = (audienceSel?.value || "") === "credit";
        const picked = new Set(checked.map((el) => el.value));
        const sum = lastRecipients
          .filter((r) => picked.has(String(r.id)))
          .reduce(
            (acc, r) =>
              acc +
              Number(
                String(credit ? r.balance : r.spend).replace(/,/g, "")
              ),
            0
          );
        countEl.textContent = `${checked.length} selected of ${total} · KSh ${money(sum)}${credit ? " due" : " spend"}.`;
      } else {
        countEl.textContent = baseCountText;
      }
    }
    if (pvMeta) {
      const group =
        audienceSel?.selectedOptions[0]?.textContent?.trim().toLowerCase() ||
        "clients";
      const via =
        channelSel?.selectedOptions[0]?.textContent?.trim() || "WhatsApp";
      const isDraft = statusSel?.value === "draft";
      const when = isDraft ? "Draft — won’t send" : "Sends now";
      const target =
        total && checked.length < total
          ? `${checked.length} selected`
          : group;
      pvMeta.textContent = `${when} · ${via} · to ${target}`;
    }
  }

  function renderRecipientList(recipients) {
    if (!listEl) return;
    listEl.innerHTML = "";
    const credit = (audienceSel?.value || "") === "credit";
    (recipients || []).forEach((r) => {
      const li = document.createElement("li");
      const name = document.createElement("span");
      name.className = "msg-recipient-name";
      name.textContent = r.name || "—";
      if (r.phone) {
        const phone = document.createElement("small");
        phone.textContent = ` · ${r.phone}`;
        name.appendChild(phone);
      }
      const amount = document.createElement("span");
      amount.className = "msg-recipient-amount";
      amount.textContent = credit
        ? `KSh ${r.balance} due`
        : `KSh ${r.spend}`;
      if (r.id) {
        const check = document.createElement("input");
        check.type = "checkbox";
        check.className = "msg-recipient-check";
        check.name = "client_ids";
        check.value = r.id;
        check.checked = true;
        li.appendChild(check);
      }
      li.appendChild(name);
      li.appendChild(amount);
      listEl.appendChild(li);
    });
    const show = !!(recipients && recipients.length);
    listEl.hidden = !show;
    if (selectBar) selectBar.hidden = !show;
    syncSelection();
  }

  let countTimer = null;
  function refreshCounts() {
    if (!countEl) {
      syncShareLinks();
      return;
    }
    window.clearTimeout(countTimer);
    countTimer = window.setTimeout(async () => {
      try {
        const resp = await fetch(
          `${window.location.pathname}?group_counts=1&${filterParams()}`,
          { credentials: "same-origin" }
        );
        const data = await resp.json();
        if (!resp.ok || !data.ok) throw new Error("count failed");
        const n = Number(data.count || 0);
        const credit = (audienceSel?.value || "") === "credit";
        const amount = credit
          ? `KSh ${data.total_balance} due`
          : `KSh ${data.total_spend} total spend`;
        lastCountText = `${n} client${n === 1 ? "" : "s"} · ${amount}`;
        baseCountText = n
          ? `${lastCountText} match these filters.`
          : "No clients match these filters.";
        lastRecipients = data.recipients || [];
        countEl.textContent = baseCountText;
        renderRecipientList(data.recipients);
      } catch (_err) {
        lastCountText = "";
        baseCountText = "Couldn't count matching clients.";
        lastRecipients = [];
        countEl.textContent = baseCountText;
        renderRecipientList([]);
      }
      syncShareLinks();
    }, 300);
  }

  function renderPreview() {
    const isDraft = statusSel?.value === "draft";
    if (submitBtn) {
      submitBtn.textContent = isDraft ? "Save draft" : "Send message";
    }
    if (!pvBody) return;
    let text = (body.value || "").trim();
    if (!text) text = "Write a message to see a preview…";
    Object.entries(sample).forEach(([key, value]) => {
      text = text.split(`{${key}}`).join(value);
    });
    pvBody.textContent = text;
    syncSelection();
  }

  root.querySelectorAll("[data-insert]").forEach((chip) => {
    chip.addEventListener("click", () => {
      const token = chip.dataset.insert;
      const start = body.selectionStart ?? body.value.length;
      const end = body.selectionEnd ?? start;
      body.value = body.value.slice(0, start) + token + body.value.slice(end);
      body.focus();
      body.selectionStart = body.selectionEnd = start + token.length;
      renderPreview();
    });
  });

  selectAllBox?.addEventListener("change", () => {
    listEl
      ?.querySelectorAll('input[name="client_ids"]')
      .forEach((el) => {
        el.checked = selectAllBox.checked;
      });
    selectAllBox.indeterminate = false;
    syncSelection();
    syncShareLinks();
  });

  form.addEventListener("input", (e) => {
    if (e.target?.name === "client_ids") {
      syncSelection();
      syncShareLinks();
      return;
    }
    renderPreview();
    refreshCounts();
  });
  form.addEventListener("change", (e) => {
    if (e.target?.name === "client_ids") {
      syncSelection();
      syncShareLinks();
      return;
    }
    syncAudience();
    renderPreview();
    refreshCounts();
  });
  syncAudience();
  renderPreview();
  refreshCounts();
})();
