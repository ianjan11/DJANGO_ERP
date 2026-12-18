(function () {
  'use strict';

  if (!window.ChartCore || !window.ChartKit) {
    console.error('[charts] chart_core.js and chart_kit.js must load before accounting_charts.js');
    return;
  }

  const K = ChartKit;

  ChartCore.register('accounting-dashboard', {
    urlSelector: '[data-accounting-charts-url]',
    urlAttribute: 'data-accounting-charts-url',
    selectors: [
      '#moveStatePieChart', '#paymentStatePieChart', '#journalPieChart',
      '#accountingTrendChart', '#topCustomersChart', '#topVendorsChart',
    ],

    render(r, h) {
      const C = h.theme;

      // Invoices vs bills
      if (r.line_chart) {
        K.multiArea('#accountingTrendChart', h, {
          labels: r.line_chart.labels,
          series: r.line_chart.series,
          colors: [C.indigo, C.rose],
          unit: 'currency',
          legendAlign: 'right',
          strokeWidth: 2,
          opacityFrom: 0.35,
        });
      }

      if (r.top_customers) K.ranking('#topCustomersChart', r.top_customers, C.indigo, h);
      if (r.top_vendors)   K.ranking('#topVendorsChart',   r.top_vendors,   C.purple, h);

      if (r.pie_move_states)    K.statusDonut('#moveStatePieChart',    r.pie_move_states,    'entries',  h);
      if (r.pie_payment_states) K.statusDonut('#paymentStatePieChart', r.pie_payment_states, 'invoices', h);
      if (r.pie_journals)       K.statusDonut('#journalPieChart',      r.pie_journals,       'journals', h);
    },
  });
})();