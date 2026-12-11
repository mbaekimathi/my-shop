(() => {
  "use strict";

  const moneyLabel = (value) => {
    const n = Number(value || 0);
    if (!Number.isFinite(n)) return "KSh 0";
    return `KSh ${n.toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
  };

  const refreshIcons = () => {
    if (window.lucide && typeof window.lucide.createIcons === "function") {
      window.lucide.createIcons();
    }
  };

  // ── Pick → open: check shelf items, then open the requisition page ──
  const openButtons = [...document.querySelectorAll("[data-req-open]")];
  openButtons.forEach((btn) => {
    btn.addEventListener("click", (event) => {
      event.preventDefault();
      const base = btn.getAttribute("data-req-url") || "";
      if (!base) return;
      const ids = [
        ...document.querySelectorAll("[data-req-pick]:checked"),
      ]
        .flatMap((el) => String(el.value || "").split(","))
        .map((part) => part.trim())
        .filter(Boolean);
      const sep = base.includes("?") ? "&" : "?";
      window.location.assign(
        base + (ids.length ? `${sep}items=${ids.join(",")}` : "")
      );
    });
  });

  // Each table's header box toggles the picks inside that table only.
  document.querySelectorAll("[data-req-pick-all]").forEach((pickAll) => {
    pickAll.addEventListener("change", () => {
      const table = pickAll.closest("table") || document;
      table
        .querySelectorAll("[data-req-pick]")
        .forEach((box) => {
          box.checked = pickAll.checked;
        });
    });
  });

  // ── Register popup: the sidebar action opens the editor modal ──
  const reqModal = document.querySelector("[data-modal='shelf-requisition']");
  if (reqModal) {
    document.body.appendChild(reqModal);
    const setReqModalOpen = (open) => {
      reqModal.hidden = !open;
      reqModal.setAttribute("aria-hidden", open ? "false" : "true");
      const anyOpen = document.querySelector(
        ".workspace-modal:not([hidden])"
      );
      document.body.classList.toggle(
        "workspace-modal-open",
        Boolean(anyOpen)
      );
      if (open) {
        refreshIcons();
        window.setTimeout(() => {
          reqModal.querySelector("[data-req-add-input]")?.focus();
        }, 40);
      }
    };
    document
      .querySelectorAll('[data-modal-open="shelf-requisition"]')
      .forEach((trigger) => {
        trigger.addEventListener("click", (event) => {
          event.preventDefault();
          setReqModalOpen(true);
        });
      });
    reqModal.querySelectorAll("[data-modal-close]").forEach((el) => {
      el.addEventListener("click", (event) => {
        event.preventDefault();
        setReqModalOpen(false);
      });
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !reqModal.hidden) setReqModalOpen(false);
    });
  }

  // ── Requisition editor ──
  const root = document.querySelector("[data-req-root]");
  if (!root) return;

  let options = [];
  try {
    options = JSON.parse(root.getAttribute("data-req-options") || "[]");
  } catch (_error) {
    options = [];
  }
  // Shop names only earn a place on the line when the scope spans shops.
  const multiShop =
    new Set(options.map((o) => o.shop_name).filter(Boolean)).size > 1;
  // On-hand wording follows the requisition kind — "On shelf" for shelf
  // requisitions, "In stock" for item requisitions.
  const onhandLabel =
    root.getAttribute("data-req-onhand") || "On shelf";

  const tbody = document.querySelector("[data-req-lines]");
  const template = document.querySelector("[data-req-template]");
  const tableEl = document.querySelector("[data-req-table]");
  const emptyEl = document.querySelector("[data-req-empty]");
  const grandEl = document.querySelector("[data-req-grand]");
  const grandLabelEl = document.querySelector("[data-req-grand-label]");
  const countEl = document.querySelector("[data-req-count]");
  const picker = root.querySelector(".req-picker");
  const addInput = root.querySelector("[data-req-add-input]");
  const resultsEl = root.querySelector("[data-req-results]");
  const submitBtn = document.querySelector("[data-req-submit]");
  const saveBtn = document.querySelector("[data-req-save]");
  const saveStatus = document.querySelector("[data-req-save-status]");
  const approvePop = document.querySelector("[data-req-approve-pop]");
  const approverInput = approvePop?.querySelector(
    "[data-req-approver-input]"
  );
  const approveBtn = approvePop?.querySelector("[data-req-approve-btn]");
  const approveStatus = approvePop?.querySelector(
    "[data-req-approve-status]"
  );
  const codeField = approvePop?.querySelector("[data-req-approver-code]");
  const registerPop = document.querySelector("[data-req-register-pop]");
  const regNameInput = registerPop?.querySelector("[data-req-reg-name]");
  const regUnitInput = registerPop?.querySelector("[data-req-reg-unit]");
  const regShopSelect = registerPop?.querySelector("[data-req-reg-shop]");
  const regBtn = registerPop?.querySelector("[data-req-register-btn]");
  const regStatus = registerPop?.querySelector("[data-req-reg-status]");
  if (!tbody || !template) return;

  const escapeHtml = (value) =>
    String(value ?? "").replace(
      /[&<>"']/g,
      (ch) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        }[ch])
    );

  const rows = () => [...tbody.querySelectorAll("[data-req-line]")];

  const syncState = () => {
    const list = rows();
    const count = list.length;
    if (emptyEl) emptyEl.hidden = count > 0;
    if (tableEl) tableEl.hidden = count === 0;
    if (countEl) {
      countEl.textContent = `${count} item${count === 1 ? "" : "s"}`;
    }
    let grand = 0;
    list.forEach((row) => {
      const qtyRaw = row.querySelector("[data-req-qty]")?.value ?? "";
      const priceRaw = row.querySelector("[data-req-price]")?.value ?? "";
      const qty = Number(qtyRaw || 0);
      const price = Number(priceRaw || 0);
      // Price is optional — a blank price leaves the line unpriced and
      // contributes nothing to the grand total.
      const priceFilled = priceRaw.trim() !== "";
      const total = qty > 0 && priceFilled && price >= 0 ? qty * price : 0;
      const totalEl = row.querySelector("[data-req-total]");
      if (totalEl) {
        totalEl.textContent = priceFilled ? moneyLabel(total) : "—";
      }
      row.classList.toggle("is-filled", qty > 0);
      grand += total;
    });
    if (grandEl) grandEl.textContent = moneyLabel(grand);
    if (grandLabelEl) {
      grandLabelEl.textContent = `Total ${moneyLabel(grand)}`;
    }
    if (submitBtn) submitBtn.disabled = count === 0;
    if (saveBtn) saveBtn.disabled = count === 0;
  };

  const addLine = (option, { custom = false, name = "" } = {}) => {
    const row = template.content.firstElementChild.cloneNode(true);
    const idField = row.querySelector("[data-req-id-field]");
    const nameHidden = row.querySelector("[data-req-name]");
    const nameLabel = row.querySelector("[data-req-name-label]");
    const nameEdit = row.querySelector("[data-req-name-edit]");
    const tagEl = row.querySelector("[data-req-tag]");
    const subEl = row.querySelector("[data-req-sub]");
    const unitInput = row.querySelector('input[name="line_unit"]');
    const unitChip = row.querySelector("[data-req-unit-chip]");
    const qtyInput = row.querySelector("[data-req-qty]");
    const priceInput = row.querySelector("[data-req-price]");

    if (custom) {
      // Free-text line: empty line_item_id + the name input posts line_name.
      if (idField) idField.value = "";
      if (nameHidden) nameHidden.remove();
      if (nameLabel) nameLabel.parentElement.hidden = true;
      if (subEl) subEl.remove();
      if (nameEdit) {
        nameEdit.hidden = false;
        nameEdit.name = "line_name";
        nameEdit.required = true;
        nameEdit.value = name;
      }
      if (tagEl) tagEl.hidden = false;
      if (unitChip) unitChip.remove();
      if (unitInput) unitInput.hidden = false;
    } else if (option) {
      if (idField) idField.value = option.id;
      if (nameHidden) nameHidden.value = option.name;
      if (nameLabel) nameLabel.textContent = option.name;
      if (subEl) {
        const bits = [];
        if (option.category) bits.push(option.category);
        if (option.on_hand_display) {
          bits.push(`${onhandLabel} ${option.on_hand_display}`);
        }
        if (multiShop && option.shop_name) bits.push(option.shop_name);
        subEl.textContent = bits.join(" · ");
        subEl.hidden = !bits.length;
      }
      // Shelf items post their own unit and show it as a chip — only
      // custom lines get an editable unit input.
      if (unitInput) unitInput.value = option.unit || "";
      if (unitChip) {
        unitChip.textContent = option.unit || "";
        unitChip.hidden = !option.unit;
      }
      // Known shelf items prefill the unit price with the last buying
      // price — editable per line and saved on the requisition only,
      // never back to the shelf item. Clearing it leaves the line
      // unpriced.
      if (priceInput) {
        priceInput.value = option.last_buying_price_display || "";
      }
      if (nameEdit) nameEdit.remove();
    } else {
      return;
    }
    tbody.prepend(row);
    refreshIcons();
    onLinesChanged();
    syncState();
    (custom ? nameEdit : qtyInput)?.focus();
  };

  const existingItemIds = () =>
    new Set(
      rows()
        .map((row) => row.querySelector('input[name="line_item_id"]')?.value)
        .filter(Boolean)
    );

  const hideResults = () => {
    if (!resultsEl) return;
    resultsEl.hidden = true;
    addInput?.setAttribute("aria-expanded", "false");
  };

  const pickOption = (option) => {
    addLine(option);
    if (addInput) addInput.value = "";
    hideResults();
  };

  const pickCustom = (name) => {
    addLine(null, { custom: true, name });
    if (addInput) addInput.value = "";
    hideResults();
  };

  // Type-to-search suggestions: they only open once something is typed.
  // Typed text that isn't an exact item leads the list as a new custom
  // line; the matching shelf items sit below it.
  const renderResults = () => {
    if (!resultsEl || !addInput) return;
    const needle = addInput.value.trim().toLowerCase();
    if (!needle) {
      // Clear stale options so Enter can't pick a hidden result.
      resultsEl.replaceChildren();
      hideResults();
      return;
    }
    const picked = existingItemIds();
    const exact = options.some(
      (option) => (option.name || "").trim().toLowerCase() === needle
    );
    resultsEl.replaceChildren();
    // Typed text that isn't an exact item leads the list as a custom
    // line — Enter then commits the name the user typed, and picking a
    // real item is one click on the matches below.
    if (!exact) {
      const addBtn = document.createElement("button");
      addBtn.type = "button";
      addBtn.className = "item-combo-result";
      addBtn.innerHTML = `
        <span class="item-combo-result-main">
          <span class="item-combo-result-name">Add “${escapeHtml(
            addInput.value.trim()
          )}”</span>
          <span class="item-combo-result-cat">New item — custom line</span>
        </span>
        <span class="item-combo-result-tag">New</span>`;
      addBtn.addEventListener("click", () =>
        pickCustom(addInput.value.trim())
      );
      resultsEl.appendChild(addBtn);
      if (registerPop) {
        const regRow = document.createElement("button");
        regRow.type = "button";
        regRow.className = "item-combo-result req-register-row";
        regRow.innerHTML = `
          <span class="item-combo-result-main">
            <span class="item-combo-result-name">Register “${escapeHtml(
              addInput.value.trim()
            )}”</span>
            <span class="item-combo-result-cat">New shelf item — saved to the shelf list</span>
          </span>
          <span class="item-combo-result-tag">Register</span>`;
        regRow.addEventListener("click", () =>
          openRegisterPop(addInput.value.trim())
        );
        resultsEl.appendChild(regRow);
      }
    }
    options
      .filter((option) => {
        const hay = `${option.name} ${option.category || ""} ${
          option.shop_name || ""
        }`.toLowerCase();
        return hay.includes(needle);
      })
      .slice(0, 8)
      .forEach((option) => {
      const taken = picked.has(String(option.id));
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "item-combo-result";
      btn.disabled = taken;
      const meta = [
        option.category,
        option.on_hand_display
          ? `${onhandLabel} ${option.on_hand_display}`
          : "",
        multiShop ? option.shop_name : "",
      ]
        .filter(Boolean)
        .join(" · ");
      btn.innerHTML = `
        <span class="item-combo-result-main">
          <span class="item-combo-result-name">${escapeHtml(option.name)}</span>
          ${meta ? `<span class="item-combo-result-cat">${escapeHtml(meta)}</span>` : ""}
        </span>
        ${
          taken
            ? '<span class="item-combo-result-tag">Added</span>'
            : option.last_buying_price_display
              ? `<span class="item-combo-result-price">${escapeHtml(option.last_buying_price_display)}</span>`
              : ""
        }`;
      btn.addEventListener("click", () => pickOption(option));
      resultsEl.appendChild(btn);
    });
    if (!resultsEl.children.length) {
      const empty = document.createElement("p");
      empty.className = "item-combo-result-empty";
      empty.textContent = "No matching items.";
      resultsEl.appendChild(empty);
    }
    resultsEl.hidden = false;
    addInput.setAttribute("aria-expanded", "true");
  };

  addInput?.addEventListener("focus", renderResults);
  addInput?.addEventListener("input", renderResults);
  addInput?.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      // Close just the suggestions — don't let it bubble to the modal's
      // own Escape handler.
      event.stopPropagation();
      hideResults();
      return;
    }
    if (event.key !== "Enter") return;
    event.preventDefault();
    renderResults();
    resultsEl
      ?.querySelector(".item-combo-result:not(:disabled)")
      ?.click();
  });
  document.addEventListener("click", (event) => {
    if (!picker?.contains(event.target)) hideResults();
  });

  tbody.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-req-remove]");
    if (!btn) return;
    event.preventDefault();
    btn.closest("[data-req-line]")?.remove();
    onLinesChanged();
    syncState();
  });

  tbody.addEventListener("input", (event) => {
    onLinesChanged();
    if (
      event.target.matches("[data-req-qty]") ||
      event.target.matches("[data-req-price]")
    ) {
      syncState();
    }
  });

  const form = root.closest("form") || document.querySelector("form");

  // ── Approval popup: submit asks for the approver's staff ID; a valid
  // code stamps it on the requisition and the form goes through. The doc
  // link itself is generated automatically when the requisition saves. ──
  const setApproveStatus = (text, isError = false) => {
    if (!approveStatus) return;
    approveStatus.textContent = text || "";
    approveStatus.classList.toggle("is-error", Boolean(isError));
    approveStatus.hidden = !text;
  };

  const setApprovePopOpen = (open) => {
    if (!approvePop) return;
    approvePop.hidden = !open;
    if (open) {
      refreshIcons();
      setApproveStatus("");
      window.setTimeout(() => approverInput?.focus(), 40);
    }
  };

  // Editing the lines voids a code already keyed in — the approver signs
  // off on what they saw.
  function onLinesChanged() {
    if (codeField) codeField.value = "";
  }

  const postForm = async (fields) => {
    const data = new FormData(form);
    data.delete("req_submit");
    Object.entries(fields).forEach(([key, value]) => data.set(key, value));
    try {
      const resp = await fetch(
        form.getAttribute("action") || window.location.href,
        {
          method: "POST",
          body: data,
          headers: { "X-Requested-With": "XMLHttpRequest" },
        }
      );
      const payload = await resp.json().catch(() => ({}));
      return { ok: resp.ok && payload.ok !== false, payload };
    } catch (_error) {
      return { ok: false, payload: {} };
    }
  };

  // ── Save for approval: persist the requisition as pending — no
  // approver staff ID needed. The printable doc it lands on is what the
  // accounts / managers approve from. ──
  const setSaveStatus = (text, isError = false) => {
    if (!saveStatus) return;
    saveStatus.textContent = text || "";
    saveStatus.classList.toggle("is-error", Boolean(isError));
    saveStatus.hidden = !text;
  };

  saveBtn?.addEventListener("click", async () => {
    if (!rows().length) {
      if (emptyEl) emptyEl.hidden = false;
      addInput?.focus();
      return;
    }
    saveBtn.disabled = true;
    setSaveStatus("Saving the requisition…");
    const { ok, payload } = await postForm({ req_generate: "1" });
    saveBtn.disabled = false;
    if (!ok) {
      setSaveStatus(
        payload.error || "Couldn't save the requisition.",
        true
      );
      return;
    }
    window.location.assign(payload.doc_url || window.location.href);
  });

  const verifyApprover = async () => {
    const code = (approverInput?.value || "").trim();
    if (!code) {
      setApproveStatus("Enter the approver's 6-digit staff ID.", true);
      approverInput?.focus();
      return;
    }
    if (approveBtn) approveBtn.disabled = true;
    setApproveStatus("Checking the staff ID…");
    const { ok, payload } = await postForm({
      req_verify: "1",
      login_code: code,
    });
    if (approveBtn) approveBtn.disabled = false;
    if (!ok) {
      setApproveStatus(
        payload.error || "That staff ID was not accepted.",
        true
      );
      approverInput?.focus();
      return;
    }
    if (codeField) codeField.value = code;
    setApprovePopOpen(false);
    form?.requestSubmit(submitBtn || undefined);
  };

  approveBtn?.addEventListener("click", verifyApprover);
  approvePop
    ?.querySelectorAll("[data-req-approve-close]")
    .forEach((el) =>
      el.addEventListener("click", () => setApprovePopOpen(false))
    );
  approverInput?.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    verifyApprover();
  });
  approvePop?.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    // Close just the popup — don't bubble to the modal's Escape handler.
    event.stopPropagation();
    setApprovePopOpen(false);
  });

  // ── Register popup: a typed name that isn't on the shelf can be saved
  // as a real shelf item, then it joins the requisition like a pick. ──
  const setRegStatus = (text, isError = false) => {
    if (!regStatus) return;
    regStatus.textContent = text || "";
    regStatus.classList.toggle("is-error", Boolean(isError));
    regStatus.hidden = !text;
  };

  const setRegisterPopOpen = (open) => {
    if (!registerPop) return;
    registerPop.hidden = !open;
    if (open) {
      refreshIcons();
      setRegStatus("");
      window.setTimeout(() => regNameInput?.focus(), 40);
    }
  };

  const openRegisterPop = (name) => {
    hideResults();
    if (regNameInput) regNameInput.value = name || "";
    setRegisterPopOpen(true);
  };

  const registerItem = async () => {
    const name = (regNameInput?.value || "").trim();
    if (!name) {
      setRegStatus("Enter the item name.", true);
      regNameInput?.focus();
      return;
    }
    if (regBtn) regBtn.disabled = true;
    setRegStatus("Registering the item…");
    const { ok, payload } = await postForm({
      req_register: "1",
      req_reg_name: name,
      req_reg_unit: (regUnitInput?.value || "").trim(),
      req_reg_shop: regShopSelect?.value || "",
    });
    if (regBtn) regBtn.disabled = false;
    if (!ok) {
      setRegStatus(
        payload.error || "Couldn't register that item.",
        true
      );
      regNameInput?.focus();
      return;
    }
    if (payload.item) options.push(payload.item);
    setRegisterPopOpen(false);
    pickOption(payload.item);
  };

  regBtn?.addEventListener("click", registerItem);
  registerPop
    ?.querySelectorAll("[data-req-register-close]")
    .forEach((el) =>
      el.addEventListener("click", () => setRegisterPopOpen(false))
    );
  [regNameInput, regUnitInput].forEach((input) =>
    input?.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      registerItem();
    })
  );
  registerPop?.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    // Close just the popup — don't bubble to the modal's Escape handler.
    event.stopPropagation();
    setRegisterPopOpen(false);
  });

  form?.addEventListener("submit", (event) => {
    if (!rows().length) {
      event.preventDefault();
      if (emptyEl) emptyEl.hidden = false;
      addInput?.focus();
      return;
    }
    if (codeField?.value || root.hasAttribute("data-req-no-approve")) {
      return;
    }
    event.preventDefault();
    setApprovePopOpen(true);
  });

  syncState();
})();
