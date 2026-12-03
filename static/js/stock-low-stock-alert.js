(() => {
  const modal = document.querySelector("[data-stock-low-stock-modal]");
  if (!modal) return;

  const dismissKey = () =>
    `stock-low-stock-dismissed:${modal.getAttribute("data-dismiss-key") || window.location.pathname}`;

  const isDismissed = () => {
    try {
      return Boolean(sessionStorage.getItem(dismissKey()));
    } catch (_) {
      return false;
    }
  };

  const markDismissed = () => {
    try {
      sessionStorage.setItem(dismissKey(), String(Date.now()));
    } catch (_) {
      /* ignore */
    }
  };

  const setOpen = (open) => {
    modal.hidden = !open;
    modal.setAttribute("aria-hidden", open ? "false" : "true");
    if (open && window.lucide?.createIcons) window.lucide.createIcons();
  };

  const dismissModal = () => {
    markDismissed();
    setOpen(false);
  };

  modal.querySelectorAll('[data-modal-close="stock-low-stock"]').forEach((el) => {
    el.addEventListener("click", dismissModal);
  });

  // Show once per session — the dismissal lives in sessionStorage.
  if (!isDismissed()) {
    setOpen(true);
  }
})();
