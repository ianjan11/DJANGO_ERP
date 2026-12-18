/**
 * chart_kit.js
 * Shared chart builders. Load after chart_core.js and before the
 * per-dashboard files (sales, purchases, accounting, inventory, product).
 *
 *   ChartKit.statusDonut(selector, data, noun, h)
 *   ChartKit.peakArea(selector, h, options)     single-series area, peak marker
 *   ChartKit.multiArea(selector, h, options)    multi-series area with legend
 *   ChartKit.columns(selector, h, options)      grouped columns
 *   ChartKit.ranking(selector, data, color, h)  horizontal ranking bars
 */
(function () {
  'use strict';

  if (!window.ChartCore) {
    console.error('[charts] chart_core.js must load before chart_kit.js');
    return;
  }

  // ── Shared constants and helpers ────────────────────────────

  // Keep in sync with h.yLabel in chart_core.js (label column width)
  const Y_COLUMN = 28;

  const PRODUCT_COLORS = ['#1f2a67', '#4a5aa8', '#7f8fd0', '#aebbe8', '#d4dbf3'];

  const HOVER_LIGHTEN = { hover: { filter: { type: 'lighten', value: 0.05 } } };

  const firstWord = v => (typeof v === 'string' ? v.split(' ')[0] : v);

  const shortLabels = labels => (labels || []).map(firstWord);

  const compact = v =>
    Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 }).format(v);

  // Short y-axis ticks (60K, 1.2M) so labels never get truncated
  const yTick = v => compact(Math.round(v));

  function legendOptions(h, extra = {}) {
    return {
      fontSize: '11px',
      fontWeight: 500,
      labels: { colors: h.theme.muted },
      markers: { width: 7, height: 7, radius: 7, offsetX: -2 },
      ...extra,
    };
  }

  function areaFill(h, { opacityFrom = 0.16, count = 1 } = {}) {
    return {
      type: 'gradient',
      gradient: {
        shade: 'light',
        type: 'vertical',
        shadeIntensity: 0,
        gradientToColors: Array(count).fill(h.theme.card),
        opacityFrom,
        opacityTo: 0,
        stops: [0, 100],
      },
    };
  }

  function xAxis(h, categories, { crosshair = true } = {}) {
    return {
      categories,
      axisBorder: { show: false },
      axisTicks: { show: false },
      tooltip: { enabled: false },
      labels: h.axisLabel({ rotate: 0, hideOverlappingLabels: true }),
      ...(crosshair && {
        crosshairs: { stroke: { color: h.theme.periwinkle, width: 1, dashArray: 4 } },
      }),
    };
  }

  function peakAnnotation(h, short, labels, idx, peak) {
    const C = h.theme;
    return {
      points: [{
        x: short[idx], y: peak, marker: { size: 0 },
        label: {
          text: `${labels[idx]}  ·  ${h.fmt(peak)}`,
          offsetY: -10,
          borderColor: C.mist,
          borderRadius: 8,
          style: {
            background: C.card, color: C.ink, fontSize: '10px', fontWeight: 600,
            padding: { left: 10, right: 10, top: 5, bottom: 5 },
          },
        },
      }],
    };
  }


  // ── Status donut: click a slice to show its count in the centre ──

  function statusDonut(selector, data, noun, h) {
    const C = h.theme, fmt = h.fmt;
    const series = data.series || [];
    const labels = data.labels || [];
    const total = series.reduce((a, b) => a + b, 0);
    let selected = null;

    const labelText = () => (selected === null ? noun : labels[selected]);
    const valueText = () => fmt(selected === null ? total : series[selected]);

    // Paint the centre directly instead of redrawing, so the slice keeps
    // its expanded state.
    function paintCenter(chartContext) {
      chartContext.w.config.plotOptions.pie.donut.labels.total.label = labelText();

      const root = chartContext.el;
      const lbl = root.querySelector('.apexcharts-datalabel-label');
      const val = root.querySelector('.apexcharts-datalabel-value');
      if (lbl) lbl.textContent = labelText();
      if (val) val.textContent = valueText();
    }

    // Apex resets the centre after its own update, so repaint afterwards.
    const repaint = (event, chartContext) => setTimeout(() => paintCenter(chartContext), 0);

    h.mount(selector, {
      chart: {
        ...h.base('donut', 230),
        events: {
          dataPointSelection(event, chartContext, config) {
            const i = config.dataPointIndex;
            selected = selected === i ? null : i;
            repaint(event, chartContext);
          },
          dataPointMouseLeave: repaint,
        },
      },
      labels,
      series: total ? series : [],
      colors: [C.purpleSoft, C.slate, C.purple, C.rose], // Pending, Ready, Completed, Cancelled
      stroke: { width: 4, colors: [C.card] },
      dataLabels: { enabled: false },
      plotOptions: {
        pie: {
          expandOnClick: true,
          donut: {
            size: '80%',
            labels: {
              show: true,
              name:  { show: true, fontSize: '11px', fontWeight: 400, color: C.purple, offsetY: 20 },
              value: { show: true, fontSize: '34px', fontWeight: 300, color: C.purple, offsetY: -12,
                       formatter: v => fmt(v) },
              total: { show: true, showAlways: true, label: noun, fontSize: '11px', fontWeight: 400,
                       color: C.purpleSoft,
                       formatter: () => (selected === null ? total : series[selected]) },
            },
          },
        },
      },
      legend: legendOptions(h, {
        position: 'bottom',
        fontSize: '10px',
        itemMargin: { horizontal: 6, vertical: 2 },
      }),
      states: { ...HOVER_LIGHTEN, active: { filter: { type: 'none' } } },
      noData: h.noDataOpts(),
      tooltip: h.tip(noun, { fillSeriesColor: false }),
    });
  }


  // ── Single-series area: thin line, faint fill, marker on the peak ──
  // options: name, labels, data, color, min, unit, annotate, yFormatter
  //   unit: 'units' | 'currency' | ... , or null for a bare number in the tooltip

  function peakArea(selector, h, o) {
    const C = h.theme, fmt = h.fmt;
    const labels = o.labels || [];
    const values = (o.data || []).map(Number);
    const color = o.color || C.indigo;
    const short = shortLabels(labels);

    const peak = Math.max(...values, 0);
    const idx = values.indexOf(peak);
    const hasPeak = peak > 0;

    const tipExtra = {
      x: { show: true, formatter: (v, opts) => labels[(opts && opts.dataPointIndex) ?? idx] || v },
    };
    if (o.unit === null) tipExtra.y = { formatter: v => fmt(v) };

    h.mount(selector, {
      chart: h.base('area', 320),
      series: [{ name: o.name, data: values }],
      colors: [color],
      stroke: { curve: 'smooth', width: 1.6, lineCap: 'round' },
      fill: areaFill(h),
      markers: {
        size: 0,
        hover: { size: 5, sizeOffset: 0 },
        colors: [C.card], strokeColors: color, strokeWidth: 2,
        discrete: hasPeak
          ? [{ seriesIndex: 0, dataPointIndex: idx, size: 6, shape: 'circle',
               fillColor: C.card, strokeColor: color }]
          : [],
      },
      dataLabels: { enabled: false },
      xaxis: xAxis(h, short),
      yaxis: { min: o.min, labels: h.yLabel({ formatter: o.yFormatter || yTick }) },
      grid: h.grid(),
      annotations: o.annotate && hasPeak ? peakAnnotation(h, short, labels, idx, peak) : {},
      legend: { show: false },
      noData: h.noDataOpts(),
      tooltip: h.tip(o.unit === null ? '' : (o.unit || 'units'), tipExtra),
    });
  }


  // ── Multi-series area with a legend ─────────────────────────
  // options: labels, series [{name, data}], colors, unit, legendAlign,
  //          strokeWidth, opacityFrom

  function multiArea(selector, h, o) {
    const fmt = h.fmt;
    const labels = o.labels || [];
    const colors = o.colors || [h.theme.indigo, h.theme.purpleSoft];

    h.mount(selector, {
      chart: h.base('area', 320),
      series: o.series || [],
      colors,
      stroke: { curve: 'smooth', width: o.strokeWidth || 1.6, lineCap: 'round' },
      fill: areaFill(h, { opacityFrom: o.opacityFrom || 0.14, count: colors.length }),
      markers: {
        size: 0,
        hover: { size: 5, sizeOffset: 0 },
        colors: [h.theme.card], strokeColors: colors, strokeWidth: 2,
      },
      dataLabels: { enabled: false },
      xaxis: xAxis(h, shortLabels(labels)),
      yaxis: { labels: h.yLabel({ formatter: yTick }) },
      grid: h.grid(),
      legend: legendOptions(h, {
        position: 'top',
        horizontalAlign: o.legendAlign || 'left',
        offsetX: 0,
        itemMargin: { horizontal: 10, vertical: 4 },
      }),
      noData: h.noDataOpts(),
      tooltip: h.tip(o.unit || 'units', {
        x: { show: true, formatter: (v, opts) => labels[(opts && opts.dataPointIndex) ?? 0] || v },
      }),
    });
  }


  // ── Grouped columns with rounded tops ───────────────────────
  // options: categories, series, colors, unit

  function columns(selector, h, o) {
    const C = h.theme, fmt = h.fmt;

    h.mount(selector, {
      chart: { ...h.base('bar', 320), stacked: false },
      series: o.series || [],
      colors: o.colors || PRODUCT_COLORS,
      plotOptions: {
        bar: { columnWidth: '55%', borderRadius: 6, borderRadiusApplication: 'end' },
      },
      stroke: { width: 2, colors: [C.card] },
      dataLabels: { enabled: false },
      xaxis: {
        categories: o.categories || [],
        axisBorder: { show: false },
        axisTicks: { show: false },
        labels: h.axisLabel({ rotate: 0, hideOverlappingLabels: true, formatter: firstWord }),
      },
      yaxis: { min: 0, labels: h.yLabel({ formatter: yTick }) },
      grid: h.grid(),
      legend: legendOptions(h, {
        position: 'top',
        horizontalAlign: 'left',
        offsetX: 0,
        itemMargin: { horizontal: 10, vertical: 4 },
      }),
      states: HOVER_LIGHTEN,
      noData: h.noDataOpts(),
      tooltip: h.tip(o.unit || 'units', { shared: false, intersect: true }),
    });
  }


  // ── Ranking bars: slim pills with the value at the end ──────

  function ranking(selector, data, color, h) {
    const C = h.theme, fmt = h.fmt;
    const values = (data.data || []).map(Number);
    const labels = data.labels || [];

    // ~38px per row: 5 rows come to about 210px
    const height = Math.max(120, labels.length * 38 + 20);

    // Headroom so the longest bar's value label doesn't clip
    const max = values.length ? Math.max(...values) : 0;
    const axisMax = max > 0 ? max * 1.28 : undefined;

    h.mount(selector, {
      chart: h.base('bar', height),
      series: [{ name: 'Value', data: values }],
      colors: [color],
      plotOptions: {
        bar: {
          horizontal: true,
          barHeight: '48%',
          borderRadius: 6,
          borderRadiusApplication: 'end',
          dataLabels: { position: 'top' },
        },
      },
      dataLabels: {
        enabled: true,
        textAnchor: 'start',
        offsetX: 6,
        formatter: compact,
        style: { fontSize: '11px', fontWeight: 600, colors: [C.ink] },
        background: { enabled: false },
        dropShadow: { enabled: false },
      },
      xaxis: {
        categories: labels,
        max: axisMax,
        axisBorder: { show: false },
        axisTicks: { show: false },
        labels: { show: false },
      },
      yaxis: {
        labels: {
          style: { fontSize: '11px', fontFamily: h.font, colors: C.ink, fontWeight: 500 },
          maxWidth: 140,
        },
      },
      grid: h.grid({ y: false }),
      legend: { show: false },
      states: HOVER_LIGHTEN,
      noData: h.noDataOpts(),
      tooltip: h.tip('currency', { y: { formatter: v => fmt(v) } }),
    });
  }


  window.ChartKit = { statusDonut, peakArea, multiArea, columns, ranking, shortLabels, Y_COLUMN };
})();