
import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.db import transaction
from django.http import Http404
from django.urls import reverse
from django.views.decorators.http import require_POST

from core.utils import htmx_error, htmx_success

from inventory.forms import (
    PhysicalAdjustmentForm,
    StockRelocateForm,
)

from inventory.models import StockLocation

from inventory.services.adjustments_and_transfers.adjust_or_transfers_service import (
    transfer_stock,
    adjust_stock,
)

from inventory.services.stock_Picking.picking_loader import load_quant

from inventory.utils.permissions import require_inventory_permission


logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# STOCK RELOCATION
# ---------------------------------------------------------------------------

@login_required
@require_POST
def stock_relocate_view(request):
    """
    Batch relocation of selected stock quants.

    Relocates the full quantity of each selected quant to
    the chosen internal destination location.
    """

    require_inventory_permission(
        request,
        "inventory.add_stockpicking",
    )

    company = request.company
    redirect_url = reverse("inventory:physical_inventory")

    # ---------------------------------------------------------
    # 1. SELECTED QUANTS
    # ---------------------------------------------------------
    quant_ids = list(
        dict.fromkeys(
            request.POST.getlist("quant_ids")
        )
    )

    if not quant_ids:
        return htmx_error(
            request,
            "No stock items selected for relocation.",
            redirect_url,
        )

    # ---------------------------------------------------------
    # 2. VALIDATE RELOCATION FORM
    # ---------------------------------------------------------
    form = StockRelocateForm(
        request.POST,
        company=company,
    )

    if not form.is_valid():
        error_msg = next(
            iter(form.errors.values())
        )[0]

        return htmx_error(
            request,
            error_msg,
            redirect_url,
        )

    dest_loc = form.cleaned_data["destination_location"]
    reason = form.cleaned_data["reason"]

    # Verify the destination independently of the form.
    if dest_loc.company_id != company.pk:
        raise PermissionDenied(
            "Destination location does not belong to the active company."
        )

    if dest_loc.usage != StockLocation.Usage.INTERNAL:
        return htmx_error(
            request,
            "Stock can only be relocated to an internal location.",
            redirect_url,
        )

    # ---------------------------------------------------------
    # 3. EXECUTE BATCH RELOCATION
    # ---------------------------------------------------------
    relocated_count = 0

    try:
        with transaction.atomic():
            for quant_id in quant_ids:

                # Load and lock quant within the active company.
                locked_quant = load_quant(
                    quant_id,
                    request=request,
                    for_update=True,
                )

                # Only internal stock can be relocated through
                # this physical inventory workflow.
                if (
                    locked_quant.location.usage
                    != StockLocation.Usage.INTERNAL
                ):
                    raise ValidationError(
                        "Only stock in internal locations can be relocated."
                    )

                # Ignore quants already at the destination.
                if locked_quant.location_id == dest_loc.pk:
                    continue

                if locked_quant.quantity <= 0:
                    continue

                transfer_stock(
                    source_quant=locked_quant,
                    quantity=locked_quant.quantity,
                    source_location=locked_quant.location,
                    destination_location=dest_loc,
                    user=request.user,
                    reason=reason,
                )

                relocated_count += 1

            if relocated_count == 0:
                return htmx_error(
                    request,
                    "Selected item(s) are already at the destination location or have no available quantity.",
                    redirect_url,
                )

    except ValidationError as e:
        messages_text = (
            "; ".join(e.messages)
            if hasattr(e, "messages")
            else str(e)
        )

        return htmx_error(
            request,
            messages_text,
            redirect_url,
        )

    except (Http404, PermissionDenied):
        raise

    except Exception:
        logger.exception(
            "Failed batch relocation for quant IDs: %s",
            quant_ids,
        )

        return htmx_error(
            request,
            "Something went wrong while relocating stock. Please try again.",
            redirect_url,
        )

    return htmx_success(
        request,
        message=(
            f"Successfully relocated {relocated_count} stock item(s)."
        ),
        redirect_url=redirect_url,
        target="#inventory-display",
    )

# ---------------------------------------------------------------------------
# PHYSICAL STOCK ADJUSTMENT
# ---------------------------------------------------------------------------
@login_required
@require_POST
def stock_adjust_view(request, quant_id):
    """
    Adjust stock based on a physical inventory count.
    """

    require_inventory_permission(
        request,
        "inventory.can_adjust_location_stock",
    )

    redirect_url = reverse("inventory:physical_inventory")

    # ---------------------------------------------------------
    # 1. VALIDATE FORM
    # ---------------------------------------------------------
    form = PhysicalAdjustmentForm(request.POST)

    if not form.is_valid():
        error_msg = next(
            iter(form.errors.values())
        )[0]

        return htmx_error(
            request,
            error_msg,
            redirect_url,
        )

    counted_qty = form.cleaned_data["counted_quantity"]
    reason = form.cleaned_data["reason"]
    expected_quantity = form.cleaned_data["expected_quantity"]

    # ---------------------------------------------------------
    # 2. EXECUTE ADJUSTMENT
    # ---------------------------------------------------------
    try:
        with transaction.atomic():

            # Load and lock quant within the active company.
            quant = load_quant(
                quant_id,
                request=request,
                for_update=True,
            )

            if (
                quant.location.usage
                != StockLocation.Usage.INTERNAL
            ):
                raise ValidationError(
                    "Physical stock adjustments are only allowed for internal locations."
                )

            picking = adjust_stock(
                quant=quant,
                counted_quantity=counted_qty,
                user=request.user,
                reason=reason,
                expected_quantity=expected_quantity,
            )

            if picking is None:
                return htmx_success(
                    request,
                    message="No difference. Stock unchanged.",
                    redirect_url=redirect_url,
                    target="#inventory-display",
                )

    except ValidationError as e:
        return htmx_error(
            request,
            "; ".join(e.messages),
            redirect_url,
        )

    except (Http404, PermissionDenied):
        raise

    except Exception:
        logger.exception(
            "Failed to adjust stock for quant ID %s",
            quant_id,
        )

        return htmx_error(
            request,
            "Something went wrong while adjusting stock. Please try again.",
            redirect_url,
        )

    return htmx_success(
        request,
        message="Stock adjusted successfully.",
        redirect_url=redirect_url,
        target="#inventory-display",
    )
