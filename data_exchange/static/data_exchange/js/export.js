// static/data_exchange/export.js
// Load once on the base page (not inside an HTMX-swapped partial).
(function () {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  /* ───────────── helpers ───────────── */

  function updateCount(modal) {
    const total = $$(".selected-export-field", modal).length;
    $("#ExportSelectedCount", modal).textContent = total;
    const empty = $("#NoExportFields", modal);
    if (empty) empty.style.display = total ? "none" : "";
  }

  function setAddButton(btn, added) {
    btn.disabled = added;
    btn.innerHTML = added
      ? '<i class="bi bi-check"></i> Added'
      : '<i class="bi bi-plus"></i> Add';
  }

  function addField(modal, name) {
    const btn = $(`.add-export-field[data-field="${name}"]`, modal);
    const list = $("#SelectedExportFields", modal);
    if (!btn || $(`.selected-export-field[data-field="${name}"]`, list)) return false;

    const item = document.createElement("div");
    item.className = "dx-field selected-export-field";
    item.dataset.field = name;
    item.innerHTML = `
      <input type="hidden" name="fields" value="${name}">
      <span class="dx-field__name"></span>
      <button type="button" class="dx-field__btn dx-field__btn--remove remove-export-field">
        <i class="bi bi-dash"></i> Remove
      </button>`;
    $(".dx-field__name", item).textContent = btn.dataset.label;
    list.appendChild(item);

    setAddButton(btn, true);
    return true;
  }

  function removeField(modal, item) {
    const btn = $(`.add-export-field[data-field="${item.dataset.field}"]`, modal);
    item.remove();
    if (btn) setAddButton(btn, false);
  }

  function markCustom(modal) {
    const select = $("#ExportTemplate", modal);
    if (select) select.value = "";
  }

  /* ───────────── templates ───────────── */

  function readData(modal) {
    const el = $("#ExportTemplateData", modal);
    try { return el ? JSON.parse(el.textContent) : { templates: {}, initial: "" }; }
    catch (_) { return { templates: {}, initial: "" }; }
  }

  function applyTemplate(modal, tpl) {
    $$(".selected-export-field", modal).forEach((item) => removeField(modal, item));
    (tpl.fields || []).forEach((name) => addField(modal, name));   // keeps template order

    if (tpl.format) {
      const radio = $(`input[name="format"][value="${tpl.format}"]`, modal);
      if (radio) radio.checked = true;
    }
    updateCount(modal);
  }

  // Preselect once, the first time the modal opens (it may arrive via HTMX swap)
  document.addEventListener("show.bs.modal", (e) => {
    const modal = e.target;
    if (modal.id !== "ExportModal" || modal.dataset.dxReady) return;
    modal.dataset.dxReady = "1";

    const data = readData(modal);
    const tpl = data.templates[data.initial];
    if (tpl) applyTemplate(modal, tpl);
    else updateCount(modal);
  });

  document.addEventListener("change", (e) => {
    if (e.target.id !== "ExportTemplate") return;
    const modal = e.target.closest("#ExportModal");
    const tpl = readData(modal).templates[e.target.value];
    if (tpl) applyTemplate(modal, tpl);          // "Custom selection" keeps the current picks
  });

  /* ───────────── add / remove clicks ───────────── */

  document.addEventListener("click", (e) => {
    const modal = e.target.closest("#ExportModal");
    if (!modal) return;

    const add = e.target.closest(".add-export-field");
    const remove = e.target.closest(".remove-export-field");

    if (add && addField(modal, add.dataset.field)) {
      markCustom(modal);
      updateCount(modal);
    }
    if (remove) {
      removeField(modal, remove.closest(".selected-export-field"));
      markCustom(modal);
      updateCount(modal);
    }
  });

  /* ───────────── submit guard ───────────── */

  document.addEventListener("htmx:beforeRequest", (e) => {
    if (e.target.id !== "ExportForm") return;

    const err = document.getElementById("ExportError");
    let msg = "";
    if (!$(".selected-export-field", e.target)) msg = "Select at least one field.";
    else if (!document.querySelector("[data-select-row]:checked")) msg = "Select at least one row to export.";

    if (msg) {
      e.preventDefault();
      err.innerHTML =
        `<div class="dx-alert dx-alert--warning"><i class="bi bi-exclamation-triangle"></i><span>${msg}</span></div>`;
    } else {
      err.innerHTML = "";
    }
  });

  /* ───────────── download trigger (HX-Trigger: ExportResponse) ───────────── */

  document.body.addEventListener("ExportResponse", (e) => {
    const url = e.detail && e.detail.url;
    if (!url) return;
    window.location.href = url;

    const el = document.getElementById("ExportModal");
    if (el && window.bootstrap) bootstrap.Modal.getInstance(el)?.hide();
  });
})();