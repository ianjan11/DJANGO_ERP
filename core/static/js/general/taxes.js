// tax.js
(function () {
  'use strict';

  const GAP = 4;        // space between trigger and menu
  const MAX_H = 220;    // matches max-height in CSS
  const MIN_W = 200;    // matches min-width in CSS
  const EDGE = 8;       // keep this far from the viewport edge
  const FLIP_BELOW = 160; // flip upward if less than this much room below

  /* ── Badge labels ─────────────────────────────────────── */

  // Update badge labels when a tax checkbox changes
  window.updateTaxLabel = function (checkbox) {
    const wrapper = checkbox.closest('.tax-dropdown-wrapper');
    const label = wrapper.querySelector('.tax-selected-label');
    const checked = wrapper.querySelectorAll(
      '.tax-dropdown-menu input[type="checkbox"]:checked'
    );

    label.textContent = '';

    if (checked.length === 0) {
      const ph = document.createElement('span');
      ph.className = 'tax-placeholder';
      // optional: <div class="tax-dropdown-wrapper" data-placeholder="Select sales taxes...">
      ph.textContent = wrapper.dataset.placeholder || 'Taxes...';
      label.appendChild(ph);
    } else {
      checked.forEach(cb => {
        const badge = document.createElement('span');
        badge.className = 'tax-badge';
        badge.textContent = cb.closest('.tax-option').textContent.trim();
        label.appendChild(badge);
      });
    }

    // dispatch so htmx picks up the change
    wrapper.dispatchEvent(new Event('change', { bubbles: true }));
  };

  /* ── Menu positioning (position: fixed) ───────────────── */

  function place(toggle) {
    const wrap = toggle.closest('.tax-dropdown-wrapper');
    if (!wrap) return;
    const trigger = wrap.querySelector('.tax-dropdown-trigger');
    const menu = wrap.querySelector('.tax-dropdown-menu');
    if (!trigger || !menu) return;

    const r = trigger.getBoundingClientRect();
    const spaceBelow = window.innerHeight - r.bottom - GAP - EDGE;
    const spaceAbove = r.top - GAP - EDGE;
    const openUp = spaceBelow < FLIP_BELOW && spaceAbove > spaceBelow;

    menu.style.minWidth = Math.max(r.width, MIN_W) + 'px';
    menu.style.maxHeight = Math.min(MAX_H, openUp ? spaceAbove : spaceBelow) + 'px';

    // keep inside the viewport horizontally
    const left = Math.max(
      EDGE,
      Math.min(r.left, window.innerWidth - menu.offsetWidth - EDGE)
    );
    menu.style.left = left + 'px';

    if (openUp) {
      menu.style.top = 'auto';
      menu.style.bottom = (window.innerHeight - r.top + GAP) + 'px';
    } else {
      menu.style.bottom = 'auto';
      menu.style.top = (r.bottom + GAP) + 'px';
    }
  }

  function closeAll(except) {
    document.querySelectorAll('.tax-toggle:checked').forEach(t => {
      if (t !== except) t.checked = false;
    });
  }

  /* ── Events (delegated, so htmx-swapped rows work) ────── */

  // Open: position the menu and close any other open dropdown
  document.addEventListener('change', function (e) {
    const t = e.target;
    if (!t.classList || !t.classList.contains('tax-toggle')) return;
    if (t.checked) {
      closeAll(t);
      place(t);
    }
  });

  // Close when clicking outside
  document.addEventListener('click', function (e) {
    if (!e.target.closest('.tax-dropdown-wrapper')) closeAll();
  });

  // Close on Escape
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') closeAll();
  });

  // Keep the menu attached to its trigger on scroll/resize
  function reposition(e) {
    if (e.target && e.target.closest && e.target.closest('.tax-dropdown-menu')) return;
    document.querySelectorAll('.tax-toggle:checked').forEach(place);
  }
  window.addEventListener('scroll', reposition, true); // capture: catches .table-wrap scrolling
  window.addEventListener('resize', reposition);

  // Close open menus before htmx swaps content, so a fixed menu isn't left orphaned
  document.body.addEventListener('htmx:beforeSwap', function () { closeAll(); });
})();