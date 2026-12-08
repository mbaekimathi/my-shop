(() => {
  "use strict";

  // Share a requisition as a PDF. Where the browser can share files the
  // OS share sheet opens (WhatsApp app on mobile, WhatsApp Desktop and
  // other targets on desktop). Where it can't, the PDF downloads and the
  // wa.me text link opens so it can be attached by hand in WhatsApp Web.
  const sharePdf = async (link) => {
    const pdfUrl = link.getAttribute("data-pdf-url") || "";
    if (!pdfUrl) {
      window.open(link.href, "_blank", "noopener");
      return;
    }
    const fileName =
      link.getAttribute("data-file-name") || "requisition.pdf";
    const text = link.getAttribute("data-share-text") || "";
    const title = link.getAttribute("data-share-title") || fileName;

    let blob;
    try {
      const resp = await fetch(pdfUrl, { credentials: "same-origin" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      blob = await resp.blob();
    } catch (_err) {
      window.open(link.href, "_blank", "noopener");
      return;
    }

    const file = new File([blob], fileName, { type: "application/pdf" });
    if (navigator.canShare && navigator.canShare({ files: [file] })) {
      try {
        await navigator.share({ files: [file], title, text });
        return;
      } catch (err) {
        if (err && err.name === "AbortError") return;
      }
    }

    const blobUrl = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = blobUrl;
    anchor.download = fileName;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(blobUrl), 10000);
    window.open(link.href, "_blank", "noopener");
  };

  document.addEventListener("click", (event) => {
    const link = event.target.closest("[data-share-wa]");
    if (!link) return;
    event.preventDefault();
    sharePdf(link);
  });
})();
