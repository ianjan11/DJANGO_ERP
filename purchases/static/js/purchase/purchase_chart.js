(function () {
  'use strict';

  if (!window.ChartCore || !window.ChartKit) {
    console.error('[charts] chart_core.js and chart_kit.js must load before purchases_charts.js');
    return;
  }

  const K = ChartKit;

  ChartCore.register('purchases-dashboard', {
    urlSelector: '[data-purchases-charts-url]',
    urlAttribute: 'data-purchases-charts-url',
    selectors: [
      '#rfqPieChart', '#purchasesOrderPieChart', '#receiptPieChart', '#invoicePieChart',
      '#stockMovementChartDashboard', '#topProductsColumnChart',
      '#bestSellingChart', '#leastSellingChart', '#topVendorsChart',
    ],

    render(r, h) {
      const C = h.theme;

      if (r.line_chart) {
        K.peakArea('#stockMovementChartDashboard', h, {
          name: 'Spend', labels: r.line_chart.labels, data: r.line_chart.data, unit: 'currency',
        });
      }

      if (r.apex_top_products) {
        K.columns('#topProductsColumnChart', h, {
          categories: r.apex_top_products.months, series: r.apex_top_products.series,
        });
      }

      if (r.best_selling)  K.ranking('#bestSellingChart',  r.best_selling,  C.purple, h);
      if (r.least_selling) K.ranking('#leastSellingChart', r.least_selling, C.slate,  h);
      if (r.top_vendors)   K.ranking('#topVendorsChart',   r.top_vendors,   C.indigo, h);

      if (r.pie_quotations) K.statusDonut('#rfqPieChart',            r.pie_quotations, 'rfqs',     h);
      if (r.pie_purchases)  K.statusDonut('#purchasesOrderPieChart', r.pie_purchases,  'orders',   h);
      if (r.pie_receipt)    K.statusDonut('#receiptPieChart',        r.pie_receipt,    'receipts', h);
      if (r.pie_invoices)   K.statusDonut('#invoicePieChart',        r.pie_invoices,   'bills',    h);
    },
  });
})();