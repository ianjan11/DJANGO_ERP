(function () {
  'use strict';

  if (!window.ChartCore || !window.ChartKit) {
    console.error('[charts] chart_core.js and chart_kit.js must load before dashboard_charts.js');
    return;
  }

  const K = ChartKit;

  ChartCore.register('inventory-dashboard', {
    urlSelector: '[data-inventory-charts-url]',
    urlAttribute: 'data-inventory-charts-url',
    selectors: [
      '#deliveryPieChart', '#receiptPieChart', '#transferPieChart', '#returnPieChart',
      '#stockMovementChartDashboard', '#topProductsColumnChart',
      '#bestSellingChart', '#leastSellingChart',
    ],

    render(r, h) {
      const C = h.theme;

      if (r.line_chart) {
        K.peakArea('#stockMovementChartDashboard', h, {
          name: 'Net sales',
          labels: r.line_chart.labels,
          data: r.line_chart.data,
          unit: 'units',
          annotate: true,            // bubble above the peak month
        });
      }

      if (r.apex_top_products) {
        K.columns('#topProductsColumnChart', h, {
          categories: r.apex_top_products.months, series: r.apex_top_products.series,
        });
      }

      if (r.best_selling)  K.ranking('#bestSellingChart',  r.best_selling,  C.purple, h);
      if (r.least_selling) K.ranking('#leastSellingChart', r.least_selling, C.slate,  h);

      if (r.pie_delivery)  K.statusDonut('#deliveryPieChart', r.pie_delivery,  'deliveries', h);
      if (r.pie_receipts)  K.statusDonut('#receiptPieChart',  r.pie_receipts,  'receipts',   h);
      if (r.pie_transfers) K.statusDonut('#transferPieChart', r.pie_transfers, 'transfers',   h);
      if (r.pie_returns)   K.statusDonut('#returnPieChart',   r.pie_returns,   'returns',    h);
    },
  });
})();