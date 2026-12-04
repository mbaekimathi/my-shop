(() => {
  "use strict";

  const moneyLabel = (value) => {
    const n = Number(value || 0);
    if (!Number.isFinite(n)) return "0";
    return n.toLocaleString(undefined, { maximumFractionDigits: 2 });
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

  // ── Requisition editor ──
  const root = document.querySelector("[data-req-root]");
  if (!root) return;

  let options = [];
  try {
    options = JSON.parse(root.getAttribute("data-req-options") || "[]");
  } catch (_error) {
    options = [];
  }
  const tbody = document.querySelector("[data-req-lines]");
  const template = document.querySelector("[data-req-template]");
  const emptyEl = document.querySelector("[data-req-empty]");
  const grandEl = document.querySelector("[data-req-grand]");
  const grandLabelEl = document.querySelector("[data-req-grand-label]");
  const countEl = document.querySelector("[data-req-count]");
  const addInput = document.querySelector("[data-req-add-input]");
  const addBtn = document.querySelector("[data-req-add]");
  const addCustomBtn = document.querySelector("[data-req-add-custom]");
  if (!tbody || !template) return;

  const rows = () => [...tbody.querySelectorAll("[data-req-line]")];

  const syncState = () => {
    const list = rows();
    const count = list.length;
    if (emptyEl) emptyEl.hidden = count > 0;
    if (countEl) {
      countEl.textContent = `${count} item${count === 1 ? "" : "s"}`;
    }
    let grand = 0;
    list.forEach((row) => {
      const qtyRaw = row.querySelector("[data-req-qty]")?.value ?? "";
      const priceRaw = row.querySelector("[data-req-price]")?.value ?? "";
      const qty = Number(qtyRaw || 0);
      const price = Number(priceRaw || 0);
      const total = qty > 0 && price >= 0 ? qty * price : 0;
      const totalEl = row.querySelector("[data-req-total]");
      if (totalEl) {
        totalEl.textContent = qty > 0 || price > 0 ? moneyLabel(total) : "—";
      }
      row.classList.toggle("is-filled", qty > 0 && priceRaw.trim() !== "");
      grand += total;
    });
    if (grandEl) grandEl.textContent = moneyLabel(grand);
    if (grandLabelEl) {
      grandLabelEl.textContent = `Total ${moneyLabel(grand)}`;
    }
  };

  const addLine = (option, { custom = false, name = "" } = {}) => {
    const row = template.content.firstElementChild.cloneNode(true);
    const idField = row.querySelector("[data-req-id-field]");
    const nameHidden = row.querySelector("[data-req-name]");
    const nameLabel = row.querySelector("[data-req-name-label]");
    const nameEdit = row.querySelector("[data-req-name-edit]");
    const subEl = row.querySelector("[data-req-sub]");
    const shopEl = row.querySelector("[data-req-shop]");
    const onHandEl = row.querySelector("[data-req-onhand]");
    const unitInput = row.querySelector('input[name="line_unit"]');
    const qtyInput = row.querySelector("[data-req-qty]");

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
    } else if (option) {
      if (idField) idField.value = option.id;
      if (nameHidden) nameHidden.value = option.name;
      if (nameLabel) nameLabel.textContent = option.name;
      if (subEl) {
        subEl.textContent = option.category || "";
        subEl.hidden = !option.category;
      }
      if (shopEl) shopEl.textContent = option.shop_name || "—";
      if (onHandEl) {
        onHandEl.textContent = option.on_hand_display || "—";
      }
      if (unitInput) unitInput.value = option.unit || "";
      if (nameEdit) nameEdit.remove();
    } else {
      return;
    }
    tbody.appendChild(row);
    refreshIcons();
    syncState();
    (custom ? nameEdit : qtyInput)?.focus();
  };

  const findOption = (text) => {
    const needle = (text || "").trim().toLowerCase();
    if (!needle) return null;
    return (
      options.find(
        (option) =>
          (option.name || "").trim().toLowerCase() === needle ||
          `${option.name} · ${option.shop_name}`.trim().toLowerCase() ===
            needle
      ) || null
    );
  };

  const existingItemIds = () =>
    new Set(
      rows()
        .map((row) => row.querySelector('input[name="line_item_id"]')?.value)
        .filter(Boolean)
    );

  const submitAdd = () => {
    const text = (addInput?.value || "").trim();
    const option = findOption(text);
    if (option) {
      if (existingItemIds().has(String(option.id))) {
        const row = rows().find(
          (r) =>
            r.querySelector('input[name="line_item_id"]')?.value ===
            String(option.id)
        );
        row?.querySelector("[data-req-qty]")?.focus();
      } else {
        addLine(option);
      }
      if (addInput) addInput.value = "";
      return;
    }
    if (text) {
      addLine(null, { custom: true, name: text });
      if (addInput) addInput.value = "";
    }
  };

  addBtn?.addEventListener("click", submitAdd);
  addCustomBtn?.addEventListener("click", () =>
    addLine(null, { custom: true, name: (addInput?.value || "").trim() })
  );
  addInput?.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    submitAdd();
  });

  tbody.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-req-remove]");
    if (!btn) return;
    event.preventDefault();
    btn.closest("[data-req-line]")?.remove();
    syncState();
  });

  tbody.addEventListener("input", (event) => {
    if (
      event.target.matches("[data-req-qty]") ||
      event.target.matches("[data-req-price]")
    ) {
      syncState();
    }
  });

  const form = root.closest("form") || document.querySelector("form");
  form?.addEventListener("submit", (event) => {
    if (!rows().length) {
      event.preventDefault();
      if (emptyEl) emptyEl.hidden = false;
      addInput?.focus();
    }
  });

  syncState();
})();
