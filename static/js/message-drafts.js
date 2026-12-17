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
  };

  function syncAudience() {
    const credit = (audienceSel?.value || "") === "credit";
    if (paymentField) {
      paymentField.style.display = credit ? "" : "none";
      paymentField.querySelectorAll("select").forEach((el) => {
        el.disabled = !credit;
      });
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
    const query = filterParams();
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
        countEl.textContent = n
          ? `${lastCountText} match these filters.`
          : "No clients match these filters.";
      } catch (_err) {
        lastCountText = "";
        countEl.textContent = "Couldn't count matching clients.";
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

    if (pvMeta) {
      const group =
        audienceSel?.selectedOptions[0]?.textContent?.trim().toLowerCase() ||
        "clients";
      const via =
        channelSel?.selectedOptions[0]?.textContent?.trim() || "WhatsApp";
      const when = isDraft ? "Draft — won’t send" : "Sends now";
      pvMeta.textContent = `${when} · ${via} · to ${group}`;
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

  form.addEventListener("input", () => {
    renderPreview();
    refreshCounts();
  });
  form.addEventListener("change", () => {
    syncAudience();
    renderPreview();
    refreshCounts();
  });
  syncAudience();
  renderPreview();
  refreshCounts();
})();
