(() => {
  const modal = document.querySelector("[data-ax-ack-modal]");
  if (!modal) return;

  const openBtn = document.querySelector("[data-ax-ack-open]");
  const form = modal.querySelector("[data-ax-ack-form]");
  const statusEl = modal.querySelector("[data-ax-ack-status]");
  const sendBtn = modal.querySelector("[data-ax-ack-send]");
  const closeEls = modal.querySelectorAll("[data-ax-ack-close]");
  const url = modal.getAttribute("data-ack-url") || "";

  const readCookie = (name) => {
    const parts = `; ${document.cookie}`.split(`; ${name}=`);
    if (parts.length === 2) {
      return decodeURIComponent(parts.pop().split(";").shift() || "");
    }
    return "";
  };

  const csrf =
    form?.querySelector("input[name=csrfmiddlewaretoken]")?.value ||
    readCookie("csrftoken") ||
    "";

  const setStatus = (message, { error = false } = {}) => {
    if (!statusEl) return;
    statusEl.hidden = !message;
    statusEl.textContent = message || "";
    statusEl.className = error ? "ax-pay-status is-error" : "ax-pay-status is-ok";
  };

  const syncBody = (open) => {
    document.body.classList.toggle("ax-follow-up-open", open);
  };

  const close = () => {
    modal.hidden = true;
    syncBody(false);
    setStatus("");
  };

  const open = () => {
    modal.hidden = false;
    syncBody(true);
    window.lucide?.createIcons?.();
    sendBtn?.focus();
  };

  openBtn?.addEventListener("click", open);
  closeEls.forEach((el) => el.addEventListener("click", close));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !modal.hidden) close();
  });

  form?.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!url) return;
    if (sendBtn) sendBtn.disabled = true;
    setStatus("Sending…");
    try {
      const response = await fetch(url, {
        method: "POST",
        headers: {
          "X-CSRFToken": csrf,
          Accept: "application/json",
        },
        body: new URLSearchParams(),
        credentials: "same-origin",
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        throw new Error(data.error || "Could not send the acknowledgment.");
      }
      const okMessage = data.message || "Acknowledgment sent.";
      const notifyFailed = data.notified === false && Boolean(data.notify_reason);
      setStatus(okMessage, { error: notifyFailed });
    } catch (err) {
      setStatus(err.message || "Could not send the acknowledgment.", { error: true });
    } finally {
      if (sendBtn) sendBtn.disabled = false;
    }
  });
})();
