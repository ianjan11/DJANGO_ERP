from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.views.generic import TemplateView
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from core.forms.company_form import CompanyForm
from core.models import Company
from core.utils import htmx_error
from users.models import CompanyMembership
from django.db import transaction
import logging

from users.services.company_bootstrap import has_any_company, assign_owner_roles

logger = logging.getLogger(__name__)


class SelectCompanyView(LoginRequiredMixin, TemplateView):
    template_name = "users/select_company.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        context["memberships"] = (
            CompanyMembership.objects
            .select_related("company")
            .filter(
                user=self.request.user,
                is_active=True,
            )
            .order_by("company__name")
        )

        return context

@login_required
@require_POST
def select_company(request):
    company_id = request.POST.get("company_id")

    membership = (
        CompanyMembership.objects
        .filter(
            user=request.user,
            company_id=company_id,
            is_active=True,
        )
        .first()
    )

    if not membership:
        messages.error(
            request,
            "You do not have access to that company.",
        )
        return redirect("users:select-company")

    request.session["active_company_id"] = membership.company_id

    return redirect("users:home")

@login_required
@require_POST
def switch_company(request, company_id):
    membership = (
        CompanyMembership.objects
        .filter(
            user=request.user,
            company_id=company_id,
            is_active=True,
        )
        .first()
    )

    if not membership:
        messages.error(
            request,
            "You do not have access to that company.",
        )
        return redirect("users:home")

    request.session["active_company_id"] = str(membership.company_id)

    return redirect("users:home")

@login_required
def create_first_company(request):
    company_form = CompanyForm(user=request.user)

    context = {
        "company_form": company_form,
        "form_context": "first_company",
        "create_url" : reverse("users:register-first-company"),
        "back_url": reverse("users:select-company"),
    }

    template = (
        "users/register_company.html"
    )

    return render(request, template, context)



@login_required
@require_POST
def register_first_company_view(request):
    # --------------------------------------------------
    # PRE-CHECK
    # --------------------------------------------------
    if has_any_company(request.user):
        return redirect("users:select-company")

    company_form = CompanyForm(
        request.POST,
        user=request.user,
    )
    # --------------------------------------------------
    # FORM VALIDATION
    # --------------------------------------------------
    if not company_form.is_valid():
        return render(
            request,
            "users/register_company.html",
            {"company_form": company_form},
            status=400,
        )

    # --------------------------------------------------
    # CREATE
    # --------------------------------------------------

    try:
        with transaction.atomic():

            # Lock user to prevent concurrent first-company creation.
            get_user_model().objects.select_for_update().get(
                pk=request.user.pk
            )

            # Recheck after acquiring lock.
            if has_any_company(request.user):
                return redirect("users:select-company")

            # First company must be active.
            company = company_form.save()

            company.is_active = True
            company.save()

            # Same transaction: no company without an owner.
            assign_owner_roles(request.user, company)

        logger.info(
            "Company created successfully: company_id=%s user_id=%s",
            company.id,
            request.user.id,
        )

        return redirect("users:select-company")

    except ValidationError as e:

        company_form.add_error(None, e)

        return render(
            request,
            "users/register_company.html",
            {"company_form": company_form},
            status=400,
        )

    except Exception:

        logger.exception(
            "Unexpected error while creating company: user_id=%s",
            request.user.id,
        )

        company_form.add_error(
            None,
            "An unexpected error occurred while creating your company. Please try again.",
        )

        return render(
            request,
            "users/register_company.html",
            {"company_form": company_form},
            status=500,
        )

