import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models.aggregates import Sum
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
)
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse

from accounting.models import Journal
from core.events import dispatch
from core.models import Currency, Partner
from core.services.document_service.core.payload_builder import build_payload
from core.services.document_service.document_service import DocumentService
from core.services.document_service.presentation.htmx_swap_service import (
    UIResponseService,
)
from core.services.tax_engine import TaxCalculatorService
from core.utils import htmx_error, htmx_success
from core.utils.company_roles import has_company_permission
from core.utils.extract_errors import extract_first_error
from inventory.models import StockLocation, StockPicking, StockQuant
from inventory.models.procurement_group import ProcurementException
from sales.events import SalesEventType
from sales.events.order_events import create_event
from sales.forms import SalesOrderForm, SalesOrderLineFormSet
from sales.models import SalesOrderLine
from sales.services.sales_order_service.creator import create_sales_order
from sales.services.sales_order_service.sales_order_confirm import (
    confirm_sales_order,
)
from sales.services.sales_order_service.sales_order_state_service import (
    SalesOrdersStateService,
)
from sales.services.sales_order_service.saler_order_loader import (
    load_sales_order,
)
from sales.utils.permissions import _sales_permissions, require_sales_permission


logger = logging.getLogger("sales.invoice")
order_state = SalesOrdersStateService()


def _load_accessible_sales_order(
    order_id,
    request,
    for_update=False,
):
    """
    Load an order through the existing company-scoped loader, then
    enforce record-level visibility for the active company membership.

    Users with sales.can_view_all_sales_orders can access all orders
    in the active company. Other users can access only orders they created.
    """
    order = load_sales_order(
        order_id=order_id,
        request=request,
        for_update=for_update,
    )

    can_view_all = has_company_permission(
        request.user,
        request.company,
        "sales.can_view_all_sales_orders",
    )

    if not can_view_all and order.created_by_id != request.user.id:
        raise Http404("Sales order not found.")

    return order


def _build_context(request, order, header_form, formset):
    fulfillment_location = (
        getattr(order, "fulfillment_location", None)
        if order
        else None
    )

    if fulfillment_location and fulfillment_location.view_location:
        location_ids = StockLocation.objects.filter(
            parent_path__startswith=(
                fulfillment_location.view_location.parent_path
            )
        ).values_list("id", flat=True)

        quants = (
            StockQuant.objects
            .filter(location_id__in=location_ids)
            .select_related("product", "location")
        )
    else:
        quants = StockQuant.objects.none()

    items = (
        SalesOrderLine.objects
        .filter(sales_order=order)
        .select_related("product")
        .order_by("-id")
        if order
        else SalesOrderLine.objects.none()
    )

    paginator = Paginator(items, 10)
    page_obj = paginator.get_page(request.GET.get("page"))

    totals = TaxCalculatorService.calculate_document_taxes(items)


    return {
        "order": order,
        "totals": totals,
        "header_form": header_form,
        "formset": formset,
        "quant": quants,
        "items": page_obj,
        "partners": Partner.objects.filter(is_active=True),
        "journals": Journal.objects.filter(
            company=request.company,
            type__in=["CASH", "BANK"],
        ),
        "currencies": Currency.objects.all(),
        "is_new": order is None,
        "partner_type": "customer",
        "flags": order_state.get_flags(order),
        "permissions": _sales_permissions(request),
        "can_view_all_sales_orders": has_company_permission(
            request.user,
            request.company,
            "sales.can_view_all_sales_orders",
        ),
        "back_url": reverse("sales:sales_orders_list"),
        "back_label": "Orders",
        "target": "#sales-display",
    }


@login_required
def sales_order_item_row(request, order_id):
    require_sales_permission(
        request,
        "sales.change_salesorder",
    )

    order = _load_accessible_sales_order(
        order_id=order_id,
        request=request,
    )

    result = order_state.is_editable(
        order
    )

    if not result:
        message = "This sales order cannot be edited right now.",

        return htmx_error(
            message=message,
            request=request,
        )

    if not order.partner_id:
        return htmx_error(
            request,
            "Please Select a Partner first and try again.",
        )

    prefix = request.GET.get("prefix", "items")

    try:
        total_forms = int(request.GET.get("total_forms", 0))
    except (TypeError, ValueError):
        return HttpResponseBadRequest("Invalid total_forms value.")

    formset = SalesOrderLineFormSet(
        instance=order,
        prefix=prefix,
        form_kwargs={"doc": order},
    )

    form = formset.empty_form
    form.prefix = f"{prefix}-{total_forms}"

    html = render_to_string(
        "sales/partials/order_item_row.html",
        {
            "form": form,
            "order": order,
        },
        request=request,
    )

    return HttpResponse(html)


@login_required
def sales_order_update(request):
    if request.method != "POST":
        return HttpResponse(status=405)

    require_sales_permission(
        request,
        "sales.change_salesorder",
    )

    order_id = request.POST.get("order_id")
    if not order_id:
        return HttpResponseBadRequest("Missing order_id")

    try:
        with transaction.atomic():
            order = _load_accessible_sales_order(
                order_id=order_id,
                request=request,
                for_update=True,
            )

            result = order_state.is_editable(
                order
            )

            if not result:
                message ="This sales order cannot be edited right now.",

                return htmx_error(
                    message=message,
                    request=request,
                )


            payload, dropped_unsaved_rows = build_payload(
                request.POST,
                doc_type="sales_order",
            )

    except ValidationError as exc:
        error_message = (
            " ".join(exc.messages)
            if hasattr(exc, "messages")
            else str(exc)
        )
        return htmx_error(
            message=error_message,
            request=request,
        )

    logger.info(
        "Applying sales order update: order_id=%s",
        order_id,
    )

    try:
        context = DocumentService().apply_state(
            doc_instance=order,
            payload=payload,
            dropped_unsaved_rows=dropped_unsaved_rows,
            request=request,
            user=request.user,
        )
    except Exception:
        logger.exception(
            "apply_state failed for order_id=%s",
            order_id,
        )
        raise

    return UIResponseService().render(
        request=request,
        payload=context,
    )


@login_required
def sales_order_totals(request, order_id):
    require_sales_permission(
        request,
        "sales.view_salesorder",
    )

    order = _load_accessible_sales_order(
        order_id=order_id,
        request=request,
    )
    items = order.lines.all()
    totals = TaxCalculatorService.calculate_document_taxes(items)


    return render(
        request,
        "sales/partials/order_totals.html",
        {"order": order, "totals": totals},
    )


@login_required
def refresh_order(request, order_id):
    require_sales_permission(
        request,
        "sales.view_salesorder",
    )

    order = _load_accessible_sales_order(
        order_id=order_id,
        request=request,
    )

    header_form = SalesOrderForm(
        request.POST or None,
        instance=order,
        company=order.company,
    )

    formset = SalesOrderLineFormSet(
        request.POST or None,
        instance=order,
        prefix="items",
        form_kwargs={"doc": order},
    )

    context = _build_context(
        request=request,
        order=order,
        header_form=header_form,
        formset=formset,
    )

    return render(
        request,
        "sales/partials/order_form_partial.html",
        context,
    )


@login_required
def sales_order_create_or_detail(request, order_id=None):
    # CREATE FLOW
    if not order_id:
        require_sales_permission(
            request,
            "sales.add_salesorder",
        )

        try:
            with transaction.atomic():
                order = create_sales_order(request)

                event = create_event(
                    event_type=SalesEventType.ORDER_CREATED,
                    user_id=request.user.id,
                    source=(
                        "htmx"
                        if request.headers.get("HX-Request")
                        else "web"
                    ),
                    payload={
                        "order_id": order.id,
                    },
                )

                transaction.on_commit(
                    lambda: dispatch(event)
                )

        except Exception:
            logger.exception("Failed to create sales order")
            messages.error(
                request,
                "Something went wrong. Please try again.",
            )
            return htmx_error(
                request,
                "Failed to initialize draft document. Please try again.",
            )

        return redirect(
            "sales:sales_order_create_or_detail",
            order_id=order.id,
        )

    # DETAIL FLOW
    require_sales_permission(
        request,
        "sales.view_salesorder",
    )

    order = _load_accessible_sales_order(
        order_id=order_id,
        request=request,
    )

    header_form = SalesOrderForm(
        request.POST or None,
        instance=order,
        company=order.company,
    )

    formset = SalesOrderLineFormSet(
        request.POST or None,
        instance=order,
        prefix="items",
        form_kwargs={"doc": order},
    )

    context = _build_context(
        request=request,
        order=order,
        header_form=header_form,
        formset=formset,
    )

    template = (
        "sales/partials/order_detail_partial.html"
        if request.headers.get("HX-Request")
        else "sales/order_detail.html"
    )

    return render(request, template, context)


@login_required
def send_order_view(request, order_id):
    require_sales_permission(
        request,
        "sales.change_salesorder",
    )

    detail_url = reverse(
        "sales:sales_order_create_or_detail",
        kwargs={"order_id": order_id},
    )

    try:
        with transaction.atomic():
            order = _load_accessible_sales_order(
                order_id=order_id,
                request=request,
                for_update=True,
            )

            result = order_state.transition(
                order,
                order_state.SENT,
            )

            if not result.get("success"):
                message = extract_first_error(
                    result.get("errors", {}),
                    "This sales order cannot be sent right now.",
                )
                raise ValidationError(message)

            order.save(update_fields=["status", "updated_at"])

            event = create_event(
                event_type=SalesEventType.ORDER_SENT,
                payload={
                    "order_id": order.pk,
                    "order_number": order.order_number,
                    "partner_id": order.partner_id,
                    "status": order.status,
                },
                user_id=request.user.pk,
            )

            transaction.on_commit(
                lambda: dispatch(event)
            )

    except ValidationError as exc:
        return htmx_error(
            request,
            str(exc),
            detail_url,
        )

    except (Http404, PermissionDenied):
        raise

    except Exception:
        logger.exception(
            "Failed to send sales order %s",
            order_id,
        )
        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    return htmx_success(
        request,
        message="Sales Order Sent Successfully",
        redirect_url=detail_url,
        target="#sales-display",
    )


@login_required
def delete_order_view(request, order_id):
    require_sales_permission(
        request,
        "sales.delete_salesorder",
    )

    detail_url = reverse("sales:sales_orders_list")

    try:
        with transaction.atomic():
            order = _load_accessible_sales_order(
                order_id=order_id,
                request=request,
                for_update=True,
            )

            if not order_state.can_delete(order):
                raise ValidationError(
                    "This sales order can no longer be deleted."
                )

            order_pk = order.pk
            partner_id = order.partner_id
            order_status = order.status

            order.delete()

            event = create_event(
                event_type=SalesEventType.ORDER_DELETED,
                payload={
                    "order_id": order_pk,
                    "partner_id": partner_id,
                    "status": order_status,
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

    except ValidationError as exc:
        return htmx_error(
            request,
            str(exc),
            detail_url,
        )

    except (Http404, PermissionDenied):
        raise

    except Exception:
        logger.exception(
            "Failed to delete sales order %s",
            order_id,
        )
        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    return htmx_success(
        request,
        message="Sales Order Deleted Successfully",
        redirect_url=detail_url,
        target="#sales-display",
    )


@login_required
def confirm_order_view(request, order_id):
    require_sales_permission(
        request,
        "sales.can_confirm_sale",
    )

    detail_url = reverse(
        "sales:sales_order_create_or_detail",
        kwargs={"order_id": order_id},
    )

    try:
        with transaction.atomic():
            order = _load_accessible_sales_order(
                order_id=order_id,
                request=request,
                for_update=True,
            )

            confirm_sales_order(order)

            event = create_event(
                event_type=SalesEventType.ORDER_CONFIRMED,
                payload={
                    "order_id": order.pk,
                    "order_number": order.order_number,
                    "partner_id": order.partner_id,
                    "status": order.status,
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

    except ProcurementException as exc:
        return htmx_error(
            request,
            f"Procurement Error: {exc}",
            detail_url,
        )

    except ValueError as exc:
        return htmx_error(
            request,
            f"Warehouse Configuration Error: {exc}",
            detail_url,
        )

    except ValidationError as exc:
        return htmx_error(
            request,
            " ".join(exc.messages),
            detail_url,
        )

    except (Http404, PermissionDenied):
        raise

    except Exception:
        logger.exception(
            "Failed to confirm sales order %s",
            order_id,
        )
        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    return htmx_success(
        request,
        message="Sales Order Confirmed Successfully",
        redirect_url=detail_url,
        target="#sales-display",
    )


@login_required
def cancel_order_view(request, order_id):
    require_sales_permission(
        request,
        "sales.can_cancel_sale",
    )

    detail_url = reverse(
        "sales:sales_order_create_or_detail",
        kwargs={"order_id": order_id},
    )

    try:
        with transaction.atomic():
            order = _load_accessible_sales_order(
                order_id=order_id,
                request=request,
                for_update=True,
            )

            previous_state = order.status

            active_deliveries = (
                StockPicking.objects
                .select_for_update()
                .filter(sales_order=order)
                .exclude(status=StockPicking.Status.CANCELLED)
            )

            result = order_state.transition(
                order,
                order_state.CANCELLED,
            )

            if not result.get("success"):
                errors = result.get("errors")

                if isinstance(errors, dict):
                    error_messages = []
                    for field_errors in errors.values():
                        if isinstance(field_errors, (list, tuple)):
                            error_messages.extend(
                                str(error) for error in field_errors
                            )
                        else:
                            error_messages.append(str(field_errors))

                    raise ValidationError(
                        error_messages
                        or "This sales order cannot be cancelled right now."
                    )

                raise ValidationError(
                    errors
                    or "This sales order cannot be cancelled right now."
                )

            # If a confirmed order is being cancelled, cancel its
            # outstanding deliveries after the state service has
            # approved the order transition.
            if previous_state == order_state.CONFIRMED:
                for delivery in active_deliveries:
                    delivery.cancel()

            order.save(
                update_fields=[
                    "status",
                    "updated_at",
                ]
            )

            event = create_event(
                event_type=SalesEventType.ORDER_CANCELLED,
                payload={
                    "order_id": order.pk,
                    "order_number": order.order_number,
                    "partner_id": order.partner_id,
                    "previous_status": previous_state,
                    "new_status": order_state.CANCELLED,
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

    except ValidationError as exc:
        message = (
            " ".join(exc.messages)
            if hasattr(exc, "messages")
            else str(exc)
        )
        return htmx_error(
            request,
            message,
            detail_url,
        )

    except PermissionDenied:
        return htmx_error(
            request,
            "You do not have permission to cancel this sales order.",
            detail_url,
        )

    except Http404:
        raise

    except Exception:
        logger.exception(
            "Failed to cancel sales order %s",
            order_id,
        )
        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    return htmx_success(
        request,
        message="Sales Order Cancelled Successfully",
        redirect_url=detail_url,
        target="#sales-display",
    )


@login_required
def reset_order_view(request, order_id):
    require_sales_permission(
        request,
        "sales.change_salesorder",
    )

    detail_url = reverse(
        "sales:sales_order_create_or_detail",
        kwargs={"order_id": order_id},
    )

    try:
        with transaction.atomic():
            order = _load_accessible_sales_order(
                order_id=order_id,
                request=request,
                for_update=True,
            )

            previous_state = order.status

            active_deliveries = (
                StockPicking.objects
                .select_for_update()
                .filter(sales_order=order)
                .exclude(status=StockPicking.Status.CANCELLED)
            )

            result = order_state.transition(
                order,
                order_state.DRAFT,
            )

            if not result.get("success"):
                errors = result.get("errors")

                if isinstance(errors, dict):
                    error_messages = []
                    for field_errors in errors.values():
                        if isinstance(field_errors, (list, tuple)):
                            error_messages.extend(
                                str(error) for error in field_errors
                            )
                        else:
                            error_messages.append(str(field_errors))

                    raise ValidationError(
                        error_messages
                        or "This sales order cannot be reset to draft right now."
                    )

                raise ValidationError(
                    errors
                    or "This sales order cannot be reset to draft right now."
                )

            # Resetting a confirmed order also requires cancelling
            # its outstanding deliveries. The state service remains
            # responsible for validating whether this transition is safe.
            if previous_state == order_state.CONFIRMED:
                for delivery in active_deliveries:
                    delivery.cancel()

            order.save(
                update_fields=[
                    "status",
                    "updated_at",
                ]
            )

            event = create_event(
                event_type=SalesEventType.ORDER_RESET_TO_DRAFT,
                payload={
                    "order_id": order.pk,
                    "order_number": order.order_number,
                    "partner_id": order.partner_id,
                    "previous_status": previous_state,
                    "new_status": order_state.DRAFT,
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

    except ValidationError as exc:
        message = (
            " ".join(exc.messages)
            if hasattr(exc, "messages")
            else str(exc)
        )
        return htmx_error(
            request,
            message,
            detail_url,
        )

    except PermissionDenied:
        return htmx_error(
            request,
            "You do not have permission to reset this sales order.",
            detail_url,
        )

    except Http404:
        raise

    except Exception:
        logger.exception(
            "Failed to reset sales order %s to draft",
            order_id,
        )
        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    return htmx_success(
        request,
        message="Sales order reset successfully.",
        redirect_url=detail_url,
        target="#sales-display",
    )
