(() => {
  const el = document.getElementById("backorder-modal");
  if (!el) return;
  let url = null;

  // Fired by the HX-Trigger header from validate_picking_view.
  document.body.addEventListener("BackorderChoice", (event) => {
    url = event.detail.url;
    document.getElementById("backorder-modal-message").textContent = event.detail.message;
    bootstrap.Modal.getOrCreateInstance(el).show();
  });

  el.addEventListener("click", (event) => {
    const button = event.target.closest("[data-backorder]");
    if (!button || !url) return;

    const target = url;
    url = null;                               // blocks a double submit
    bootstrap.Modal.getInstance(el).hide();

    htmx.ajax("POST", target, {
      values: { backorder: button.dataset.backorder },
      swap: "none",                           // the server's headers drive the update
    });
  });

  // Clean up when the modal is dismissed without a choice (X / Discard /
  // backdrop): clear the pending URL so a stale choice can never fire.
  el.addEventListener("hidden.bs.modal", () => {
    url = null;
    const message = document.getElementById("backorder-modal-message");
    if (message) message.textContent = "";
  });
})();