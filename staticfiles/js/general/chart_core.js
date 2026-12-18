(function () {
  'use strict';

  // ============================================================
  // Theme (read from CSS tokens, with fallbacks)
  // ============================================================

  const DEFAULTS = {
    purple:     '#1f2a67',
    purpleSoft: '#9fb0e3',
    indigo:     '#1f2a67',
    slate:      '#4a5aa8',
    periwinkle: '#d4dbf3',
    mist:       '#e6e9f7',
    lavender:   '#f4f5fc',
    ink:        '#1b2250',
    muted:      '#9aa1bf',
    rose:       '#e59ab0',
    card:       '#ffffff',
  };

  const DEFAULT_FONT = "'Inter', 'DM Sans', system-ui, sans-serif";

  let C = { ...DEFAULTS };
  let FONT = DEFAULT_FONT;

  function token(name, fallback) {
    const value = getComputedStyle(document.documentElement)
      .getPropertyValue(name)
      .trim();
    return value || fallback;
  }

  function loadTheme() {
    const accent = token('--color-deep-indigo', DEFAULTS.indigo);

    C = {
      ...DEFAULTS,
      purple: accent,
      indigo: accent,
      mist:   token('--color-mist',      DEFAULTS.mist),
      ink:    token('--color-deep-ink',  DEFAULTS.ink),
      muted:  token('--color-fog',       DEFAULTS.muted),
      card:   token('--surface-card',    DEFAULTS.card),
    };
    FONT = token('--font-suisseintl', DEFAULT_FONT);

    return C;
  }

  // ============================================================
  // Option helpers (passed to every module as `h`)
  // ============================================================

  const fmt = value =>
    Number(value).toLocaleString(undefined, { maximumFractionDigits: 2 });

  function base(type, height) {
    return {
      type,
      height,
      fontFamily: FONT,
      foreColor: C.muted,
      background: 'transparent',
      toolbar: { show: false },
      zoom: { enabled: false },
      parentHeightOffset: 0,
      offsetX: 0,
      offsetY: 0,
      dropShadow: { enabled: false },
      animations: {
        enabled: true,
        easing: 'easeinout',
        speed: 600,
        animateGradually: { enabled: true, delay: 40 },
        dynamicAnimation: { enabled: false }, // avoids re-animating on updateOptions
      },
    };
  }

  // Zero padding by default so the plot sits flush with the card padding.
  // Pass { y: false } to hide horizontal gridlines,
  // and { padding: { right: 8 } } to override any side.
  function grid(options = {}) {
    return {
      borderColor: C.mist,
      strokeDashArray: 0,
      xaxis: { lines: { show: false } },
      yaxis: { lines: { show: options.y !== false } },
      padding: { top: 0, right: 0, bottom: 0, left: 0, ...options.padding },
    };
  }

  function axisLabel(extra = {}) {
    return {
      style: {
        fontSize: '10px',
        fontFamily: FONT,
        colors: C.muted,
        fontWeight: 500,
      },
      ...extra,
    };
  }

  // Y-axis labels, left-aligned. Their exact position is measured and
  // corrected by alignToHeader() below.
  //   yaxis: { labels: h.yLabel({ formatter: v => fmt(Math.round(v)) }) }
  function yLabel(extra = {}) {
    return axisLabel({
      align: 'left',
      offsetX: 0,
      maxWidth: 48,
      ...extra,
    });
  }

  function tip(unit, extra = {}) {
    return {
      theme: 'light',
      style: { fontSize: '11px', fontFamily: FONT },
      y: { formatter: value => `${fmt(value)} ${unit}` },
      marker: { show: true },
      ...extra,
    };
  }

  function noDataOpts() {
    return {
      text: 'No data yet',
      align: 'center',
      verticalAlign: 'middle',
      style: { color: C.muted, fontSize: '12px', fontFamily: FONT },
    };
  }

  // ============================================================
  // ApexCharts instance management
  // ============================================================

  const instances = {};

  function destroy(selector) {
    const instance = instances[selector];
    if (!instance) return;

    try {
      if (instance.observer) instance.observer.disconnect();
      instance.chart.destroy();
    } catch (error) {
      console.warn('[charts] destroy error:', selector, error);
    }
    delete instances[selector];
  }

  function isMounted(selector, element) {
    const instance = instances[selector];
    return Boolean(
      instance &&
      instance.element === element &&
      element.isConnected
    );
  }

  // ── Align the chart's left edge with the card header ────────
  // Apex reserves its own space left of the plot, and how much depends on
  // the labels. So measure it: pull the chart left by that amount and make
  // the canvas wider by the same amount so the right edge stays put.
  // Also lines the legend's first marker up with the header.

  const rectLeft = el => el.getBoundingClientRect().left;

  function measureInsets(element) {
    const base = rectLeft(element);
    const labels = Array.from(element.querySelectorAll('.apexcharts-yaxis-label'));
    const marker = element.querySelector('.apexcharts-legend-marker');
    return {
      labelInset: labels.length
        ? Math.max(0, Math.round(Math.min(...labels.map(rectLeft)) - base)) : 0,
      legendInset: marker ? Math.max(0, Math.round(rectLeft(marker) - base)) : null,
    };
  }

  function applyAlignment(instance) {
    const { element, chart } = instance;
    const parent = element.parentElement;
    if (!parent || !element.isConnected) return;

    const width = parent.clientWidth;
    const inset = instance.labelInset || 0;

    element.style.transform = inset ? `translateX(-${inset}px)` : '';
    instance.appliedWidth = width;

    const placeLegend = () => {
      const legend = element.querySelector('.apexcharts-legend');
      const marker = element.querySelector('.apexcharts-legend-marker');
      if (!legend || !marker) return;
      legend.style.transform = '';
      const shift = Math.round(rectLeft(marker) - rectLeft(parent));
      if (shift) legend.style.transform = `translateX(${-shift}px)`;
    };

    if (inset) {
      Promise.resolve(chart.updateOptions({ chart: { width: width + inset } }, true, false))
        .then(placeLegend)
        .catch(() => {});
    } else {
      placeLegend();
    }
  }

  function alignToHeader(selector) {
    const instance = instances[selector];
    if (!instance || !instance.element.isConnected) return;

    const { labelInset } = measureInsets(instance.element);
    instance.labelInset = labelInset;
    applyAlignment(instance);

    // Re-apply when the card width changes (sidebar, window resize).
    instance.observer = new ResizeObserver(() => {
      if (instance.element.parentElement.clientWidth !== instance.appliedWidth) {
        requestAnimationFrame(() => applyAlignment(instance));
      }
    });
    instance.observer.observe(instance.element.parentElement);
  }

  function hasYAxisColumn(options) {
    const type = options.chart && options.chart.type;
    const horizontal = options.plotOptions && options.plotOptions.bar &&
      options.plotOptions.bar.horizontal;
    return (type === 'area' || type === 'bar') && !horizontal;
  }

  function mount(selector, options) {
    const element = document.querySelector(selector);

    if (!element) {
      console.warn('[charts] container not found:', selector);
      return null;
    }

    // Already rendered into this exact element: leave it alone so
    // unrelated HTMX swaps don't replay animations.
    if (isMounted(selector, element)) {
      return instances[selector].chart;
    }

    // Element was replaced (or never mounted): clean up and rebuild.
    destroy(selector);
    element.innerHTML = '';

    const chart = new ApexCharts(element, options);
    instances[selector] = { element, chart };

    chart.render()
      .then(() => {
        // Vertical area / column charts only; donuts and ranking bars
        // have no y-axis column.
        if (hasYAxisColumn(options)) alignToHeader(selector);
      })
      .catch(error => {
        console.error('[charts] render error:', selector, error);
      });

    return chart;
  }

  function pruneDetached() {
    Object.keys(instances).forEach(selector => {
      if (!instances[selector].element.isConnected) destroy(selector);
    });
  }

  // ============================================================
  // Data fetching
  // ============================================================

  async function fetchData(url) {
    try {
      const response = await fetch(url, {
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return await response.json();
    } catch (error) {
      console.error('[charts] fetch error:', error);
      return null;
    }
  }

  // ============================================================
  // Module registration and boot
  // ============================================================

  const modules = {};
  const loading = {};

  function register(name, config) {
    if (modules[name]) {
      console.warn(`[charts] module already registered: ${name}`);
      return;
    }
    modules[name] = config;
  }

  function getModuleUrl(config) {
    const holder = document.querySelector(config.urlSelector);
    return holder
      ? holder.getAttribute(config.urlAttribute)
      : config.fallbackUrl || null;
  }

  async function bootModule(name) {
    const config = modules[name];
    if (!config || loading[name]) return;

    // Only boot when at least one container is present and not yet mounted.
    const pending = config.selectors.some(selector => {
      const element = document.querySelector(selector);
      return element && !isMounted(selector, element);
    });
    if (!pending) return;

    const url = getModuleUrl(config);
    if (!url) {
      console.warn(`[charts] URL not found for module: ${name}`);
      return;
    }

    if (typeof ApexCharts === 'undefined') {
      console.error('[charts] ApexCharts is not loaded.');
      return;
    }

    loading[name] = true;

    try {
      const data = await fetchData(url);
      if (!data) return;

      loadTheme();

      config.render(data, {
        theme: C,
        font: FONT,
        fmt,
        base,
        grid,
        axisLabel,
        yLabel,
        tip,
        noDataOpts,
        mount,
      });
    } catch (error) {
      console.error(`[charts] module initialization failed: ${name}`, error);
    } finally {
      loading[name] = false;
    }
  }

  function bootCharts() {
    pruneDetached();
    Object.keys(modules).forEach(bootModule);
  }

  // ============================================================
  // Lifecycle: page events, HTMX, DOM changes
  // ============================================================

  let timer = null;

  function scheduleBoot() {
    clearTimeout(timer);
    timer = setTimeout(bootCharts, 30);
  }

  // Events bubble to document, so listening there is enough.
  // `pageshow` fires on window only, so it is registered separately.
  [
    'DOMContentLoaded',
    'popstate',

    // HTMX 2.x
    'htmx:afterSwap',
    'htmx:afterSettle',
    'htmx:afterOnLoad',
    'htmx:historyRestore',

    // HTMX 4.x
    'htmx:after:swap',
    'htmx:after:settle',
    'htmx:after:load',
    'htmx:history:restore',
    'htmx:after:init',
  ].forEach(name => document.addEventListener(name, scheduleBoot));

  window.addEventListener('pageshow', scheduleBoot);

  // Catch containers inserted without an HTMX event.
  // Ignore nodes Apex itself adds, otherwise every render re-triggers a boot.
  function isRelevantNode(node) {
    return (
      node.nodeType === 1 &&
      !node.closest('.apexcharts-canvas') &&
      !node.classList.contains('apexcharts-canvas') &&
      !node.classList.contains('apexcharts-tooltip')
    );
  }

  function watchDom() {
    if (!document.body || watchDom.active) return;
    watchDom.active = true;

    new MutationObserver(mutations => {
      const relevant = mutations.some(m =>
        Array.from(m.addedNodes).some(isRelevantNode)
      );
      if (relevant) scheduleBoot();
    }).observe(document.body, { childList: true, subtree: true });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', watchDom);
  } else {
    watchDom();
  }

  // ============================================================
  // Public API
  // ============================================================

  window.ChartCore = {
    register,
    boot: bootCharts,
    destroy,
    pruneDetached,
    get theme() { return C; },
  };

  window.bootCharts = bootCharts;
})();