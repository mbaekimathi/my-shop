(function () {
  "use strict";

  document.querySelectorAll("[data-till-tabs]").forEach((nav) => {
    const ledger = nav.closest("[data-till-ledger]");
    if (!ledger) return;
    nav.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-till-tab]");
      if (!btn || !nav.contains(btn)) return;
      const key = btn.getAttribute("data-till-tab");
      nav.querySelectorAll("[data-till-tab]").forEach((tab) => {
        const on = tab === btn;
        tab.classList.toggle("is-active", on);
        tab.setAttribute("aria-selected", on ? "true" : "false");
      });
      ledger
        .querySelectorAll("[data-till-panel]")
        .forEach((panel) => {
          panel.hidden = panel.getAttribute("data-till-panel") !== key;
        });
    });
  });
})();
