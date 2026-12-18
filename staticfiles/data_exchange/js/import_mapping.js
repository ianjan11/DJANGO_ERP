/* Builds the interactive mapping controls from #ImportMappingData.
   Server (HTMX) stays the source of truth: this only edits the draft and
   writes it to #ImportMappingInput before "Test import" is submitted. */
(function () {
  "use strict";

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;   // textContent: headers are user data
    return n;
  }

  function init(root) {
    var dataEl = root.querySelector("#ImportMappingData");
    var table = root.querySelector("#ImportMappingTable");
    if (!dataEl || !table || table.dataset.ready === dataEl.textContent.length + "") return;

    var data = JSON.parse(dataEl.textContent);
    var input = root.querySelector("#ImportMappingInput");
    var testBtn = root.querySelector("#ImportTestBtn");
    var unmappedBox = root.querySelector("#ImportUnmapped");
    var state = {};
    data.fields.forEach(function (f) { state[f.target] = f.current || ""; });
    var selects = {}, badges = {}, rows = {};

    table.textContent = "";
    var head = el("div", "dx-map__row dx-map__row--head");
    ["Field", "File column", "Match"].forEach(function (t) { head.appendChild(el("span", null, t)); });
    table.appendChild(head);

    data.fields.forEach(function (f) {
      var row = el("div", "dx-map__row");
      var target = el("div", "dx-map__target", f.label);
      if (f.required) target.appendChild(el("span", "dx-map__req", "*"));
      target.appendChild(el("small", null, f.type));

      var sel = el("select", "dx-select");
      sel.disabled = data.locked;
      sel.setAttribute("aria-label", "File column for " + f.label);
      var ignore = el("option", null, f.required ? "— Select column —" : "— Ignore —");
      ignore.value = "";
      sel.appendChild(ignore);
      data.headers.forEach(function (h) {
        var o = el("option", null, h); o.value = h; sel.appendChild(o);
      });
      sel.value = state[f.target];
      sel.addEventListener("change", function () {
        state[f.target] = sel.value;
        refresh(true, f.target);
      });

      var badge = el("span", "dx-conf");
      row.appendChild(target); row.appendChild(sel); row.appendChild(badge);
      table.appendChild(row);
      selects[f.target] = sel; badges[f.target] = badge; rows[f.target] = row;
    });

    function refresh(manual, changed) {
      var used = {};
      Object.keys(state).forEach(function (t) { if (state[t]) used[state[t]] = t; });

      var missing = false;
      data.fields.forEach(function (f) {
        var sel = selects[f.target];
        // prevent duplicate source assignment: disable options used by other fields
        Array.prototype.forEach.call(sel.options, function (o) {
          o.disabled = !!o.value && used[o.value] !== undefined && used[o.value] !== f.target;
        });
        var isMissing = f.required && !state[f.target];
        missing = missing || isMissing;
        rows[f.target].classList.toggle("is-missing", isMissing);

        var b = badges[f.target], label, cls;
        if (!state[f.target]) { label = "—"; cls = "none"; }
        else if (state[f.target] !== f.suggested) { label = "Manual"; cls = "manual"; }
        else if (f.status === "ambiguous") { label = "Check"; cls = "ambiguous"; }
        else { label = Math.round(f.confidence * 100) + "%"; cls = f.level; }
        b.className = "dx-conf dx-conf--" + cls;
        b.textContent = label;
      });

      var left = data.headers.filter(function (h) { return used[h] === undefined; });
      if (unmappedBox) {
        unmappedBox.textContent = left.length ? "Columns not imported: " + left.join(", ") : "";
      }
      var summary = root.querySelector("#ImportMappingSummary");
      if (summary) {
        var mapped = Object.keys(state).filter(function (t) { return state[t]; }).length;
        summary.textContent = mapped + " of " + data.fields.length + " fields mapped"
          + (left.length ? " · " + left.length + " file column" + (left.length === 1 ? "" : "s") + " not imported" : "")
          + (missing ? " · required field missing" : "");
      }
      if (input) input.value = JSON.stringify(state);
      if (testBtn) testBtn.disabled = missing || data.locked;
    }

    refresh(false);
    table.dataset.ready = dataEl.textContent.length + "";
  }

  function initConfirm(root) {
    var box = root.querySelector("#ImportConfirm");
    var run = root.querySelector("#ImportRunBtn");
    var hidden = root.querySelector("#ImportConfirmInput");
    if (!box || !run || !hidden || box.dataset.bound) return;
    box.dataset.bound = "1";
    function sync() { run.disabled = !box.checked; hidden.value = box.checked ? "1" : ""; }
    box.addEventListener("change", sync); sync();
  }

  function initUpload(root) {
    root.querySelectorAll(".dx-drop").forEach(function (drop) {
      var file = drop.querySelector("input[type=file]");
      var name = drop.querySelector("[data-dx-filename]");
      if (!file || drop.dataset.bound) return;
      drop.dataset.bound = "1";
      file.addEventListener("change", function () {
        if (file.files[0] && name) name.textContent = file.files[0].name;
      });
      ["dragenter", "dragover"].forEach(function (ev) {
        drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.add("is-dragover"); });
      });
      ["dragleave", "drop"].forEach(function (ev) {
        drop.addEventListener(ev, function () { drop.classList.remove("is-dragover"); });
      });
      drop.addEventListener("drop", function (e) {
        e.preventDefault();
        if (e.dataTransfer.files.length) { file.files = e.dataTransfer.files; file.dispatchEvent(new Event("change")); }
      });
    });
  }

  // ── Keep the user's place when a row edit/exclude/reset re-renders the step ──
  // (otherwise every fix throws them back to the top of a long page)
  var keep = null, lastCell = null;
  function scrollBox() { return document.querySelector(".dx-lines__scroll"); }

  document.addEventListener("focusin", function (e) {
    var c = e.target.closest && e.target.closest("[data-cell]");
    if (c) lastCell = c.getAttribute("data-cell");
  });

  // htmx 4 event names: htmx:before:request / htmx:after:swap / htmx:after:settle.
  document.addEventListener("htmx:before:request", function (e) {
    var src = e.target;
    var isRowAction = src && src.closest && src.hasAttribute && src.hasAttribute("hx-post") &&
      src.closest("#ImportLines");
    if (!isRowAction) { keep = null; return; }
    var box = scrollBox();
    keep = { y: window.scrollY, top: box ? box.scrollTop : 0, left: box ? box.scrollLeft : 0 };
  });

  function restore() {
    if (!keep) return;
    var k = keep; keep = null;
    var box = scrollBox();
    window.scrollTo(0, k.y);
    if (box) { box.scrollTop = k.top; box.scrollLeft = k.left; }
    // tabbing to the next cell: put the cursor back where the user is
    var a = document.activeElement;
    if (lastCell && (!a || a === document.body)) {
      var el = document.querySelector('[data-cell="' + lastCell + '"]');
      if (el) el.focus({ preventScroll: true });
    }
  }

  // Every init is idempotent (guards via data-ready / data-bound), so boot(document)
  // is safe after any swap. htmx 4 event names: htmx:after:swap / htmx:after:settle.
  function boot(root) { init(root); initConfirm(root); initUpload(root); }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { boot(document); });
  } else {
    boot(document);
  }
  document.addEventListener("htmx:after:swap", function () { boot(document); restore(); });
  document.addEventListener("htmx:after:settle", function () { boot(document); });
})();