(() => {
    "use strict";

    let errorTimeout = null;

    // ============================================================
    // DOM HELPERS
    // ============================================================

    function getModal() {
        return document.getElementById("CreditNoteModal");
    }

    function getErrorBox() {
        return document.getElementById("form-error");
    }

    function getTableBody() {
        return document.getElementById("credit-items-body");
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

        errorTimeout = setTimeout(clearError, 5000);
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
                <td colspan="5" class="table-empty">
                    <div class="table-empty-icon">
                        <i class="bi bi-inbox"></i>
                    </div>

                    <div class="table-empty-title">
                        No products added yet
                    </div>

                    <div class="table-empty-desc">
                        Select an invoice line above and click Add Line.
                    </div>
                </td>
            </tr>
        `;
    }

    function resetCreditForm() {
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

    function cleanupCreditModal() {
        const modalElement = getModal();

        if (!modalElement) return;

        if (!window.bootstrap) {
            console.error("Bootstrap is not available.");
            return;
        }

        const modalInstance =
            bootstrap.Modal.getOrCreateInstance(modalElement);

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

        modalInstance.dispose();
        modalElement.remove();
    }

    // ============================================================
    // CREDIT AMOUNT VALIDATION
    // ============================================================

    function validateCreditAmount(input) {
        if (!input) return false;

        const value = Number(input.value);
        const max = Number(input.dataset.maxAmount);

        if (!Number.isFinite(value) || !Number.isFinite(max)) {
            return false;
        }

        return value > 0 && value <= max;
    }

    // ============================================================
    // ADD INVOICE LINE
    // ============================================================

    document.addEventListener("click", function (e) {
        const addButton = e.target.closest("#add-product-btn");

        if (!addButton) return;

        const productSelect = getProductSelect();
        const tableBody = getTableBody();

        if (!productSelect || !tableBody) return;

        const option = productSelect.selectedOptions[0];

        if (!option || !option.value) {
            showError("Please select an invoice line.");
            return;
        }

        const lineId = option.value;

        if (rowExists(lineId)) {
            showError("This invoice line has already been added.");
            return;
        }

        const productName =
            option.dataset.productName || "Unknown product";

        const invoiceQty = Number(option.dataset.quantity || 0);
        const invoiceAmount = Number(option.dataset.amount || 0);
        const availableAmount =
            Number(option.dataset.availableAmount || 0);

        const productId = option.dataset.productId || "";

        if (
            !Number.isFinite(availableAmount) ||
            availableAmount <= 0
        ) {
            showError(
                `${productName} has no remaining amount available for credit.`
            );
            return;
        }

        const noItemsRow = document.getElementById("no-items-row");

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
            </td>

            <td class="col-left">
                ${formatAmount(invoiceQty)}
            </td>

            <td class="col-right">
                ${formatAmount(invoiceAmount)}
            </td>

            <td class="col-right">
                <input
                    type="number"
                    name="credit_amount_${safeLineId}"
                    class="form-control credit-amount"
                    min="0.01"
                    max="${availableAmount}"
                    step="0.01"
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
                    class="btn btn-sm btn-danger remove-credit-row"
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
    // REMOVE INVOICE LINE
    // ============================================================

    document.addEventListener("click", function (e) {
        const removeButton =
            e.target.closest(".remove-credit-row");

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
    // CREDIT AMOUNT INPUT VALIDATION
    // ============================================================

    document.addEventListener("input", function (e) {
        const input = e.target.closest(".credit-amount");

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
                `Credit amount cannot exceed ${formatAmount(max)}.`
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
            const modal = source?.closest("#CreditNoteModal");

            if (!modal) return;

            if (!hasRows()) {
                e.preventDefault();

                showError(
                    "Add at least one invoice line to credit."
                );

                return;
            }

            let valid = true;

            getRows().forEach(row => {
                const input = row.querySelector(".credit-amount");

                if (!validateCreditAmount(input)) {
                    valid = false;
                }
            });

            if (!valid) {
                e.preventDefault();

                showError(
                    "Please enter a valid credit amount for every line."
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

            const modal = source?.closest("#CreditNoteModal");

            if (!modal) return;

            const response = ctx.response?.raw;

            if (!response) return;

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

            const notification = triggerData.showNotification;

            if (!notification) return;

            // The global HTMX notification handler displays the message.
            // Close the modal only after a successful credit note.
            if (notification.level === "success") {
                cleanupCreditModal();
            }
        }
    );

    // ============================================================
    // RESET WHEN MODAL CLOSES
    // ============================================================

    document.addEventListener(
        "hidden.bs.modal",
        function (e) {
            if (e.target?.id !== "CreditNoteModal") {
                return;
            }

            resetCreditForm();
        }
    );

})();