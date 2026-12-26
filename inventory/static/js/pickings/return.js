(() => {
    "use strict";

    let errorTimeout = null;

    // ============================================================
    // DOM HELPERS
    // ============================================================

    function getModal() {
        return document.getElementById("ReturnModal");
    }

    function getErrorBox() {
        return document.getElementById("form-error");
    }

    function getTableBody() {
        return document.getElementById("returns-items-body");
    }

    function getProductSelect() {
        return document.getElementById("product-select");
    }

    function getRows() {
        const tableBody = getTableBody();

        return tableBody
            ? tableBody.querySelectorAll("tr[data-line-id]")
            : [];
    }

    function hasRows() {
        return getRows().length > 0;
    }

    function rowExists(lineId) {
        const tableBody = getTableBody();

        if (!tableBody) return false;

        return !!tableBody.querySelector(
            `tr[data-line-id="${CSS.escape(String(lineId))}"]`
        );
    }

    function escapeHtml(value) {
        return String(value).replace(/[&<>"']/g, char => ({
            "&": "&amp;",
            "<": "&lt;",
            ">": "&gt;",
            '"': "&quot;",
            "'": "&#039;"
        })[char]);
    }

    // ============================================================
    // ERROR HANDLING
    // ============================================================

    function showError(message) {
        const errorBox = getErrorBox();

        if (!errorBox) return;

        errorBox.textContent = message;
        errorBox.classList.add("visible");

        if (errorTimeout) {
            clearTimeout(errorTimeout);
        }

        errorTimeout = setTimeout(() => {
            clearError();
        }, 5000);
    }

    function clearError() {
        const errorBox = getErrorBox();

        if (errorTimeout) {
            clearTimeout(errorTimeout);
            errorTimeout = null;
        }

        if (!errorBox) return;

        errorBox.textContent = "";
        errorBox.classList.remove("visible");
    }

    // ============================================================
    // FORMATTING
    // ============================================================

    function formatAmount(value) {
        const number = Number(value);

        if (!Number.isFinite(number)) {
            return "0.00";
        }

        return number.toLocaleString(undefined, {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2
        });
    }

    // ============================================================
    // TABLE RESET
    // ============================================================

    function resetItemsTable() {
        const tableBody = getTableBody();

        if (!tableBody) return;

        tableBody.innerHTML = `
            <tr id="no-items-row">
                <td colspan="3" class="table-empty">
                    <div class="table-empty-icon">
                        <i class="bi bi-inbox"></i>
                    </div>

                    <div class="table-empty-title">
                        No products added yet
                    </div>

                    <div class="table-empty-desc">
                        Select a picking line above and click Add Line.
                    </div>
                </td>
            </tr>
        `;
    }

    function resetReturnForm() {
        resetItemsTable();
        clearError();

        const productSelect = getProductSelect();

        if (productSelect) {
            productSelect.value = "";
        }
    }

    // ============================================================
    // MODAL CLEANUP
    // ============================================================

    function cleanupReturnModal() {
        const modalElement = getModal();

        if (!modalElement) return;

        if (!window.bootstrap) {
            console.error("Bootstrap is not available.");
            return;
        }

        const modalInstance =
            bootstrap.Modal.getOrCreateInstance(modalElement);

        // Allow Bootstrap to finish its hide transition and backdrop
        // cleanup before disposing or removing the modal element.
        if (modalElement.classList.contains("show")) {

            modalElement.addEventListener(
                "hidden.bs.modal",
                function () {
                    modalInstance.dispose();
                    modalElement.remove();
                },
                { once: true }
            );

            modalInstance.hide();
            return;
        }

        // Already hidden: safe to dispose and remove.
        modalInstance.dispose();
        modalElement.remove();
    }

    // ============================================================
    // RETURN QUANTITY VALIDATION
    // ============================================================

    function validateReturnQuantity(input) {
        if (!input) return false;

        const value = Number(input.value);
        const max = Number(input.dataset.maxAmount);

        if (!Number.isFinite(value) || !Number.isFinite(max)) {
            return false;
        }

        return value > 0 && value <= max;
    }

    // ============================================================
    // ADD PICKING LINE
    // ============================================================

    document.addEventListener("click", function (e) {
        const addButton = e.target.closest("#add-product-btn");

        if (!addButton) return;

        const productSelect = getProductSelect();
        const tableBody = getTableBody();

        if (!productSelect || !tableBody) return;

        const option = productSelect.selectedOptions[0];

        if (!option || !option.value) {
            showError("Please select a picking line.");
            return;
        }

        const lineId = option.value;

        if (rowExists(lineId)) {
            showError("This picking line has already been added.");
            return;
        }

        const productName =
            option.dataset.productName || "Unknown product";

        const deliveredQty = Number(option.dataset.quantity || 0);
        const availableAmount =
            Number(option.dataset.availableQuantity || 0);

        const productId = option.dataset.productId || "";

        if (
            !Number.isFinite(availableAmount) ||
            availableAmount <= 0
        ) {
            showError(
                `${productName} has no remaining quantity available for return.`
            );
            return;
        }

        const noItemsRow =
            document.getElementById("no-items-row");

        if (noItemsRow) {
            noItemsRow.remove();
        }

        const safeLineId = escapeHtml(lineId);
        const safeProductId = escapeHtml(productId);
        const safeProductName = escapeHtml(productName);

        const row = document.createElement("tr");

        row.dataset.lineId = lineId;

        row.innerHTML = `
            <td>
                <strong>${safeProductName}</strong>

                <input
                    type="hidden"
                    name="line_id_${safeLineId}"
                    value="${safeLineId}"
                >

                <input
                    type="hidden"
                    name="product_id_${safeLineId}"
                    value="${safeProductId}"
                >

                <div class="text-muted small">
                    Delivered: ${formatAmount(deliveredQty)}
                </div>
            </td>

            <td class="col-right">
                <input
                    type="number"
                    name="return_qty_${safeLineId}"
                    class="form-control return-qty"
                    min="1"
                    max="${availableAmount}"
                    step="1"
                    value="${availableAmount.toFixed(2)}"
                    data-max-amount="${availableAmount}"
                    required
                >

                <small class="text-muted">
                    Max: ${formatAmount(availableAmount)}
                </small>
            </td>

            <td class="col-center">
                <button
                    type="button"
                    class="btn btn-sm btn-danger remove-return-row"
                >
                    Remove
                </button>
            </td>
        `;

        tableBody.appendChild(row);

        productSelect.value = "";

        clearError();
    }, true);

    // ============================================================
    // REMOVE PICKING LINE
    // ============================================================

    document.addEventListener("click", function (e) {
        const removeButton =
            e.target.closest(".remove-return-row");

        if (!removeButton) return;

        const row = removeButton.closest("tr");

        if (!row) return;

        row.remove();

        if (!hasRows()) {
            resetItemsTable();
        }

        clearError();
    }, true);

    // ============================================================
    // QUANTITY INPUT VALIDATION
    // ============================================================

    document.addEventListener("input", function (e) {
        const input = e.target.closest(".return-qty");

        if (!input) return;

        const max = Number(input.dataset.maxAmount);
        const value = Number(input.value);

        if (!Number.isFinite(value)) return;

        if (value < 0) {
            input.value = "0";
            return;
        }

        if (value > max) {
            input.value = max.toFixed(2);

            showError(
                `Return quantity cannot exceed ${formatAmount(max)}.`
            );

            return;
        }

        clearError();
    });

    // ============================================================
    // VALIDATE BEFORE HTMX REQUEST
    // ============================================================

    document.body.addEventListener(
        "htmx:before:request",
        function (e) {

            const source = e.detail.ctx.sourceElement;
            const modal = source?.closest("#ReturnModal");

            if (!modal) return;

            if (!hasRows()) {
                e.preventDefault();

                showError(
                    "Add at least one line to return."
                );

                return;
            }

            let valid = true;

            getRows().forEach(row => {
                const input = row.querySelector(".return-qty");

                if (!validateReturnQuantity(input)) {
                    valid = false;
                }
            });

            if (!valid) {
                e.preventDefault();

                showError(
                    "Please enter a valid return quantity for every line."
                );

                return;
            }

            clearError();
        }
    );

    // ============================================================
    // HTMX RESPONSE
    // ============================================================

    document.body.addEventListener(
        "htmx:after:request",
        function (e) {

            const ctx = e.detail.ctx;
            const source = ctx.sourceElement;

            const modal = source?.closest("#ReturnModal");

            if (!modal) return;

            const response = ctx.response?.raw;

            if (!response) return;

            // The Django helpers return 204 for both success and
            // application errors. The HX-Trigger header distinguishes
            // the notification level.
            const triggerHeader =
                response.headers.get("HX-Trigger");

            if (!triggerHeader) return;

            let triggerData;

            try {
                triggerData = JSON.parse(triggerHeader);
            } catch (error) {
                console.error(
                    "Could not parse HX-Trigger response header:",
                    error
                );
                return;
            }

            const notification =
                triggerData.showNotification;

            if (!notification) return;

            // Django already triggers the global notification.
            // Do not call notify() again here.
            if (notification.level === "success") {
                cleanupReturnModal();
            }
        }
    );

    // ============================================================
    // RESET WHEN MODAL IS CLOSED
    // ============================================================

    document.addEventListener(
        "hidden.bs.modal",
        function (e) {

            if (
                !e.target ||
                e.target.id !== "ReturnModal"
            ) {
                return;
            }

            resetReturnForm();
        }
    );

})();