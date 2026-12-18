(function () {
  'use strict';

  if (!window.ChartCore || !window.ChartKit) {
    console.error('[charts] chart_core.js and chart_kit.js must load before product_charts.js');
    return;
  }

  const K = ChartKit;

  const toNumbers = list => (list || []).map(Number);

  function setText(selector, value) {
    const element = document.querySelector(selector);
    if (element) element.textContent = value ?? '—';
  }

  // ── Product name, SKU and stock summary ─────────────────────
  function renderProductInfo(product, stock, h) {
    if (product) {
      setText('#productChartName', product.name);
      setText('#productChartSku', product.sku || 'No SKU');
    }

    if (!stock) return;

    const uom = product?.uom ? ` ${product.uom}` : '';

    setText('#productOnHand',    `${h.fmt(stock.on_hand || 0)}${uom}`);
    setText('#productReserved',  `${h.fmt(stock.reserved || 0)}${uom}`);
    setText('#productAvailable', `${h.fmt(stock.available_to_sale || 0)}${uom}`);
  }

  ChartCore.register('product-charts', {
    urlSelector: '[data-product-charts-url]',
    urlAttribute: 'data-product-charts-url',
    selectors: [
      '#productSalesChart',
      '#productRevenueChart',
      '#productMovementChart',
      '#productNetFlowChart',
    ],

    render(r, h) {
      const C = h.theme;

      renderProductInfo(r.product, r.stock_summary, h);

      // Invoiced quantity per month
      if (r.sales_chart) {
        K.peakArea('#productSalesChart', h, {
          name: 'Invoiced quantity',
          labels: r.sales_chart.labels,
          data: r.sales_chart.quantity,
          min: 0,
          unit: 'units',
          annotate: true,
        });
      }

      // Revenue per month
      if (r.revenue_trend_chart) {
        K.peakArea('#productRevenueChart', h, {
          name: 'Revenue',
          labels: r.revenue_trend_chart.labels,
          data: r.revenue_trend_chart.data,
          color: C.purple,
          min: 0,
          unit: null,                 // bare number in the tooltip
          annotate: true,
        });
      }

      // Stock movements
      if (r.stock_movement_chart) {
        const m = r.stock_movement_chart;
        K.columns('#productMovementChart', h, {
          categories: m.labels,
          colors: [C.purple, C.purpleSoft, C.rose, C.slate],
          series: [
            { name: 'Receipts',         data: toNumbers(m.receipts) },
            { name: 'Deliveries',       data: toNumbers(m.deliveries) },
            { name: 'Customer Returns', data: toNumbers(m.customer_returns) },
            { name: 'Supplier Returns', data: toNumbers(m.supplier_returns) },
          ],
        });
      }

      // Net sales vs net purchases
      if (r.sales_purchase_chart) {
        const f = r.sales_purchase_chart;
        K.multiArea('#productNetFlowChart', h, {
          labels: f.labels,
          colors: [C.indigo, C.purpleSoft],
          unit: 'units',
          series: [
            { name: 'Net Sales',     data: toNumbers(f.net_sales) },
            { name: 'Net Purchases', data: toNumbers(f.net_purchases) },
          ],
        });
      }
    },
  });
})();