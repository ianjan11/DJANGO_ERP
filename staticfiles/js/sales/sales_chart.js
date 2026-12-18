(function () {
  'use strict';

  if (!window.ChartCore || !window.ChartKit) {
    console.error('[charts] chart_core.js and chart_kit.js must load before sales_charts.js');
    return;
  }

  const K = ChartKit;

  ChartCore.register('sales-dashboard', {
    urlSelector: '[data-sales-charts-url]',
    urlAttribute: 'data-sales-charts-url',
    selectors: [
      '#quotationPieChart', '#salesOrderPieChart', '#deliveryPieChart', '#invoicePieChart',
      '#stockMovementChartDashboard', '#topProductsColumnChart',
      '#bestSellingChart', '#leastSellingChart', '#topCustomersChart',
    ],

    render(r, h) {
      const C = h.theme;

      if (r.line_chart) {
        K.peakArea('#stockMovementChartDashboard', h, {
          name: 'Revenue', labels: r.line_chart.labels, data: r.line_chart.data, unit: 'currency',
        });
      }

      if (r.apex_top_products) {
        K.columns('#topProductsColumnChart', h, {
          categories: r.apex_top_products.months, series: r.apex_top_products.series,
        });
      }

      if (r.best_selling)  K.ranking('#bestSellingChart',  r.best_selling,  C.purple, h);
      if (r.least_selling) K.ranking('#leastSellingChart', r.least_selling, C.slate,  h);
      if (r.top_customers) K.ranking('#topCustomersChart', r.top_customers, C.indigo, h);

      if (r.pie_quotations) K.statusDonut('#quotationPieChart',  r.pie_quotations, 'quotes',     h);
      if (r.pie_sales)      K.statusDonut('#salesOrderPieChart', r.pie_sales,      'orders',     h);
      if (r.pie_delivery)   K.statusDonut('#deliveryPieChart',   r.pie_delivery,   'deliveries', h);
      if (r.pie_invoices)   K.statusDonut('#invoicePieChart',    r.pie_invoices,   'invoices',   h);
    },
  });
})();