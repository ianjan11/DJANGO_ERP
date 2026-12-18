import logging
from django.contrib.auth.hashers import make_password
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render

from platform_registry.forms.signup_form import AccountSignupForm
from platform_registry.models import AccountRegistry, ProvisioningJob
from platform_registry.tasks import run_provisioning_job

logger = logging.getLogger(__name__)


def account_signup_view(request):
    form = AccountSignupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        account_code = form.cleaned_data["account_code"]
        company_name = form.cleaned_data["company_name"]
        admin_email = form.cleaned_data["admin_email"]
        password_hash = make_password(form.cleaned_data["password"])

        try:
            with transaction.atomic(using="default"):
                account = AccountRegistry.objects.using("default").create(
                    account_code=account_code,
                    name=company_name,
                )
                job = ProvisioningJob.objects.using("default").create(
                    account=account,
                    admin_email=admin_email,
                    admin_password_hash=password_hash,
                )

                def _enqueue_job(job_id=str(job.id)):
                    try:
                        run_provisioning_job.delay(job_id)
                    except Exception:
                        logger.exception("Failed to enqueue provisioning job %s", job_id)

                transaction.on_commit(_enqueue_job)

            return redirect("platform:provisioning", account_code=account.account_code)
        except IntegrityError:
            form.add_error("account_code", "That workspace address is already taken.")

    return render(request, "platform/signup.html", {"form": form})