
import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import render, redirect, get_object_or_404
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_POST

from core.events import dispatch
from core.utils import htmx_error, htmx_success

from inventory.events import InventoryEventType
from inventory.forms.stock_operation_form import (
    StockPickingHeaderForm,
    StockMoveFormSet,
)
from inventory.models import StockPickingType
from inventory.models.procurement_group import ProcurementException

from inventory.services.stock_Picking.picking_loader import load_picking
from inventory.services.stock_picking_document_service.picking_state_service import PickingStateService
from inventory.services.stock_Picking.picking_chain import chain_context
from inventory.services.stock_Picking.returns_service import get_returnable_lines
from inventory.services.stock_Picking.picking_service import create_stock_picking

from inventory.services.stock_picking_document_service.core.picking_payload_builder import (
    build_payload,
)
from inventory.services.stock_picking_document_service.picking_document_service import (
    DocumentService,
)
from inventory.services.stock_picking_document_service.presentation.picking_htmx_swap_service import (
    UIResponseService,
)

from inventory.utils.permissions import (
    require_inventory_permission,
    _inventory_permissions,
)

from sales.events.order_events import create_event

from .picking import PICKING_LIST_URLS, PICKING_TYPE_MAPPING
from django import forms


logger = logging.getLogger("sales.invoice")

picking_state = PickingStateService()


PICKING_LABELS = {
    "incoming": "receipt",
    "outgoing": "delivery order",
    "internal": "internal transfer",
}




# ==========================================================
# PERMISSION HELPERS
# ==========================================================

def _require_backorder_permission(request):
    """
    Backorder creation changes the stock picking document, so it uses
    the standard stock-picking change permission.
    """
    require_inventory_permission(
        request,
        "inventory.change_stockpicking",
    )


# ==========================================================
# STATE VALIDATION
# ==========================================================
def _check(picking, action):
    """
    Ask the state service; raise ValidationError with its
    messages if the requested transition is not allowed.
    """
    result = picking_state.check(
        picking,
        action,
    )

    if result.get("errors"):
        raise ValidationError(result["errors"])

# ==========================================================
# PICKING DETAIL CONTEXT
# ==========================================================

def _build_context(request, picking):

    form_data = request.POST if request.method == "POST" else None

    header_form = StockPickingHeaderForm(
        form_data,
        company=request.company,
        instance=picking,
    )

    formset = StockMoveFormSet(
        form_data,
        instance=picking,
        prefix="items",
        form_kwargs={
            "company": request.company,
            "picking": picking,
            "picking_status": picking.status,
        },
    )

    backorder = picking.backorders.all()

    stock_moves = picking.moves.all().order_by("-created_at")

    paginator = Paginator(stock_moves, 10)

    lines = paginator.get_page(
        request.GET.get("page")
    )

    return_lines = get_returnable_lines(picking)

    code = picking.picking_type.code

    back_url, label = PICKING_LIST_URLS.get(
        code,
        ("inventory:receipt_list", "Receipts"),
    )



    return {
        "picking": picking,
        "backorder": backorder,
        "lines": lines,
        "return_lines": return_lines,
        "formset": formset,
        "header_form": header_form,
        "flags": picking_state.get_flags(picking),
        "back_url": reverse(back_url),
        "back_label": label,
        "target": "#inventory-display",
        "permissions": _inventory_permissions(request),
        **chain_context(picking),
    }


# ==========================================================
# CREATE / DETAIL
# ==========================================================

@login_required
def picking_create_or_detail_view(request, picking_id=None):

    # --------------------------------------------------
    # CREATE PICKING
    # --------------------------------------------------

    if not picking_id:

        require_inventory_permission(
            request,
            "inventory.add_stockpicking",
        )



        picking_type_key = request.GET.get("picking_type")

        if picking_type_key not in PICKING_TYPE_MAPPING:
            messages.error(
                request,
                "Invalid picking operation type.",
            )
            return redirect("inventory:receipt_list")


        url, label = PICKING_LIST_URLS[picking_type_key]

        fallback_url = reverse(url)

        operation_code = PICKING_TYPE_MAPPING[picking_type_key]

        if operation_code == "return":
            return htmx_error(
                request,
                "Return pickings must be created from an original completed picking. "
                "Open the original delivery or receipt and create the return from there.",
            )

        try:
            with transaction.atomic():

                picking_type = (
                    StockPickingType.objects
                    .select_related(
                        "warehouse",
                        "default_source_location",
                        "default_dest_location",
                    )
                    .filter(
                        warehouse__company=request.company,
                        active=True,
                        code=operation_code,
                    )
                    .first()
                )

                if not picking_type:
                    messages.error(
                        request,
                        "No active operation type is configured for this company.",
                    )
                    return redirect(fallback_url)

                picking = create_stock_picking(
                    request,
                    picking_type=picking_type,
                )

        except PermissionDenied:
            raise

        except Exception:
            logger.exception(
                "Failed to create picking for type '%s'.",
                picking_type_key,
            )

            messages.error(
                request,
                "Failed to initialize document. Please try again.",
            )

            return htmx_error(
                request,
                "Failed to initialize document. Please try again.",
            )

        return redirect(
            "inventory:picking_detail",
            picking_id=picking.pk,
        )

    # --------------------------------------------------
    # VIEW PICKING
    # --------------------------------------------------

    require_inventory_permission(
        request,
        "inventory.view_stockpicking",
    )

    picking = load_picking(
        picking_id=picking_id,
        request=request,
    )

    context = _build_context(
        request,
        picking,
    )

    template = (
        "inventory/pickings/partials/picking_details_partial.html"
        if request.headers.get("HX-Request")
        else "inventory/pickings/picking_details.html"
    )

    return render(
        request,
        template,
        context,
    )

# ==========================================================
# ADD ITEM ROW
# ==========================================================

@login_required
def picking_item_row(request, picking_id):



    require_inventory_permission(
        request,
        "inventory.change_stockpicking",
    )

    picking = load_picking(
        picking_id,
        request,
    )

    result = picking_state.is_editable(
        picking
    )

    if not result:
        label = PICKING_LABELS.get(picking.picking_type.code, "picking")
        message = f"This {label} can no longer be edited in its current state."

        return htmx_error(
            message=message,
            request=request,
        )

    if  picking_state.picking_source(picking):
        return htmx_error(
            request,
            message="Cannot add lines to a transfer originated from an order."
        )


    prefix = request.GET.get("prefix", "items")

    try:
        total_forms = max(
            0,
            int(request.GET.get("total_forms", 0)),
        )
    except (TypeError, ValueError):
        return HttpResponseBadRequest("Invalid total_forms value.")

    form_data = request.POST if request.method == "POST" else None

    formset = StockMoveFormSet(
        form_data,
        instance=picking,
        prefix="items",
        form_kwargs={
            "company": request.company,
            "picking": picking,
            "picking_status": picking.status,
        },
    )

    form = formset.empty_form

    form.prefix = f"{prefix}-{total_forms}"

    html = render_to_string(
        "inventory/pickings/partials/item_row.html",
        {
            "form": form,
            "picking": picking,
        },
        request=request,
    )

    return HttpResponse(html)

# ==========================================================
# UPDATE PICKING DOCUMENT
# ==========================================================
@login_required
@require_POST
def picking_update(request):

    require_inventory_permission(
        request,
        "inventory.change_stockpicking",
    )

    picking_id = request.POST.get("picking_id")

    if not picking_id:
        return HttpResponseBadRequest("Missing picking_id")

    payload, dropped_unsaved_rows = build_payload(request.POST)

    try:
        with transaction.atomic():

            picking = load_picking(
                picking_id,
                request,
                for_update=True,
            )

            result = picking_state.is_editable(
                picking
            )

            if not result:
                label = PICKING_LABELS.get(picking.picking_type.code, "picking")
                message = f"This {label} can no longer be edited in its current state."

                return htmx_error(
                    message=message,
                    request=request,
                )

            context = DocumentService().apply_state(
                picking=picking,
                payload=payload,
                dropped_unsaved_rows=dropped_unsaved_rows,
                request=request,
            )

    except Http404:
        raise

    except PermissionDenied:
        raise

    except Exception:
        logger.exception(
            "apply_state failed for picking_id=%s",
            picking_id,
        )
        raise

    return UIResponseService().render(
        request=request,
        payload=context,
    )



# ==========================================================
# CONFIRM PICKING
# ==========================================================

@login_required
@require_POST
def confirm_picking_view(request, picking_id):

    require_inventory_permission(
        request,
        "inventory.can_confirm_stock_picking",
    )

    detail_url = reverse(
        "inventory:picking_detail",
        kwargs={"picking_id": picking_id},
    )

    try:
        with transaction.atomic():

            picking = load_picking(
                picking_id,
                request=request,
                for_update=True,
            )

            _check(picking, "confirm")

            moves = picking.moves.all()

            if not moves.exists():
                raise ValidationError(
                    "Please add at least one item before confirming this transfer."
                )

            picking.action_confirm()

            # No event here: PICKING_CONFIRMED already means
            # completed to the existing event handlers.

    except Http404:
        raise

    except PermissionDenied:
        raise

    except ValidationError as e:
        return htmx_error(
            request,
            "; ".join(e.messages),
            detail_url,
        )

    except ProcurementException as e:
        return htmx_error(
            request,
            str(e),
            detail_url,
        )

    except Exception:
        logger.exception(
            "Failed to confirm picking %s",
            picking_id,
        )

        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    return htmx_success(
        request,
        message="Picking confirmed.",
        redirect_url=detail_url,
        target="#inventory-display",
    )

# ==========================================================
# ASSIGN PICKING
# ==========================================================
@login_required
@require_POST
def assign_picking_view(request, picking_id):

    require_inventory_permission(
        request,
        "inventory.can_assign_stock_picking",
    )

    detail_url = reverse(
        "inventory:picking_detail",
        kwargs={"picking_id": picking_id},
    )

    try:
        with transaction.atomic():

            picking = load_picking(
                picking_id,
                request=request,
                for_update=True,
            )

            _check(picking, "assign")

            shortages = picking.action_assign(
                allow_break=True,
            )

            shortage_names = [
                f"{move.product.name} (short {quantity})"
                for move, quantity in shortages.items()
            ]

    except Http404:
        raise

    except PermissionDenied:
        raise

    except ValidationError as e:
        return htmx_error(
            request,
            "; ".join(e.messages),
            detail_url,
        )

    except ProcurementException as e:
        return htmx_error(
            request,
            str(e),
            detail_url,
        )

    except Exception:
        logger.exception(
            "Failed to assign picking %s",
            picking_id,
        )

        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    if shortage_names:
        message = (
            "Reserved what was available. Not enough stock for: "
            + ", ".join(shortage_names)
            + "."
        )
    else:
        message = "Stock reserved."

    return htmx_success(
        request,
        message=message,
        redirect_url=detail_url,
        target="#inventory-display",
    )

# ==========================================================
# VALIDATE PICKING
# ==========================================================
# POSTed "backorder" value -> create_backorder. Anything else = not chosen yet.
BACKORDER_CHOICES = {"create": True, "no_backorder": False}


@login_required
@require_POST
def validate_picking_view(request, picking_id):

    require_inventory_permission(
        request,
        "inventory.can_validate_stock_picking",
    )

    detail_url = reverse(
        "inventory:picking_detail",
        kwargs={"picking_id": picking_id},
    )

    choice = BACKORDER_CHOICES.get(request.POST.get("backorder"))

    try:
        with transaction.atomic():

            picking = load_picking(
                picking_id,
                request=request,
                for_update=True,
            )

            _check(picking, "validate")

            has_shortfall = picking.needs_backorder()

            if has_shortfall and choice is None:
                # Nothing is written; the modal posts back with the choice.
                return htmx_success(
                    request,
                    message="Picking needs backorder choice",
                    trigger={
                        "BackorderChoice": {
                            "message": (
                                "Requirements were not fulfilled. Would you "
                                "prefer to create a backorder?"
                            ),
                            "url": request.path,
                        }
                    },
                )

            backorder = picking.validate(
                create_backorder=choice,
                user=request.user,
            )

            # Validation may create a backorder.
            # If the user lacks that permission, raising here
            # rolls back the entire transaction.
            if backorder:
                _require_backorder_permission(request)

            event = create_event(
                event_type=InventoryEventType.PICKING_CONFIRMED,
                payload={
                    "picking_id": picking.pk,
                    "reference": picking.name,
                    "backorder_id": (
                        backorder.pk if backorder else None
                    ),
                },
                user_id=request.user.pk,
                source=(
                    "htmx"
                    if request.headers.get("HX-Request")
                    else "web"
                ),
            )

            transaction.on_commit(
                lambda: dispatch(event)
            )

    except Http404:
        raise

    except PermissionDenied:
        raise

    except ValidationError as e:
        logger.exception(e)
        return htmx_error(
            request,
            "; ".join(e.messages),
            detail_url,
        )

    except ProcurementException as e:
        return htmx_error(
            request,
            str(e),
            detail_url,
        )

    except Exception:
        logger.exception(
            "Failed to validate picking %s",
            picking_id,
        )

        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    if backorder:
        message = (
            f"Picking partially validated. Backorder {backorder.name} "
            "was created for items that could not be fulfilled."
        )
    elif has_shortfall:
        message = "Picking validated. The remaining quantities were cancelled."
    else:
        message = "Picking validated successfully."

    return htmx_success(
        request,
        message=message,
        redirect_url=detail_url,
        target="#inventory-display",
    )
# ==========================================================
# CANCEL PICKING
# ==========================================================
@login_required
@require_POST
def cancel_picking_view(request, picking_id):

    require_inventory_permission(
        request,
        "inventory.can_cancel_stock_picking",
    )

    detail_url = reverse(
        "inventory:picking_detail",
        kwargs={"picking_id": picking_id},
    )

    try:
        with transaction.atomic():

            picking = load_picking(
                picking_id,
                request=request,
                for_update=True,
            )

            _check(picking, "cancel")

            previous_status = picking.status

            picking.cancel()

            event = create_event(
                event_type=InventoryEventType.PICKING_CANCELLED,
                payload={
                    "picking_id": picking.pk,
                    "previous_status": previous_status,
                },
                user_id=request.user.pk,
            )

            transaction.on_commit(
                lambda: dispatch(event)
            )

    except Http404:
        raise

    except PermissionDenied:
        raise

    except ValidationError as e:
        return htmx_error(
            request,
            "; ".join(e.messages),
            detail_url,
        )

    except Exception:
        logger.exception(
            "Failed to cancel picking %s",
            picking_id,
        )

        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    return htmx_success(
        request,
        message="Picking cancelled successfully.",
        redirect_url=detail_url,
        target="#inventory-display",
    )

# ==========================================================
# NEXT PICKING IN CHAIN
# ==========================================================

@login_required
def get_next_picking_view(request, picking_id):

    require_inventory_permission(
        request,
        "inventory.view_stockpicking",
    )

    picking = load_picking(
        picking_id,
        request=request,
    )

    next_picking = (
        picking.next_pickings()
        .filter(company=request.company)
        .first()
    )

    if next_picking is None:
        messages.info(
            request,
            "This is the last step of the transfer chain.",
        )

        return redirect(
            "inventory:picking_detail",
            picking_id=picking.pk,
        )

    return redirect(
        "inventory:picking_detail",
        picking_id=next_picking.pk,
    )

# ==========================================================
# PREVIOUS PICKING IN CHAIN
# ==========================================================

@login_required
def get_previous_picking_view(request, picking_id):

    require_inventory_permission(
        request,
        "inventory.view_stockpicking",
    )

    picking = load_picking(
        picking_id,
        request=request,
    )

    previous_picking = (
        picking.previous_pickings()
        .filter(company=request.company)
        .first()
    )

    if previous_picking is None:
        messages.info(
            request,
            "This is the first step of the transfer chain.",
        )

        return redirect(
            "inventory:picking_detail",
            picking_id=picking.pk,
        )

    return redirect(
        "inventory:picking_detail",
        picking_id=previous_picking.pk,
    )


@login_required
@require_POST
def picking_received_qty(request, picking_id, move_id):
    require_inventory_permission(request, "inventory.change_stockpicking")
    prefix = request.POST.get("row_prefix", "")
    try:
        qty = forms.DecimalField(
            required=False, min_value=0, max_digits=14, decimal_places=6
        ).clean(request.POST.get(f"{prefix}-quantity_done"))   # blank -> None
        with transaction.atomic():

            picking = load_picking(picking_id, request, for_update=True)
            if not picking.shows_done:
                raise ValidationError("Done quantity applies only to order transfers.")
            move = get_object_or_404(picking.moves, pk=move_id)

            move.set_done_quantity(qty)
    except ValidationError as e:
        return htmx_error(request, "; ".join(e.messages))
    return HttpResponse(status=204)


