# users/views/find_account.py
import re
from django import forms
from django.conf import settings
from django.shortcuts import redirect, render
from platform_registry.validators import ACCOUNT_CODE_PATTERN

_CODE_RE = re.compile(ACCOUNT_CODE_PATTERN)


class FindAccountForm(forms.Form):
    account_code = forms.CharField(
        max_length=63,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "acme-corp"}),
    )

    def clean_account_code(self):
        code = self.cleaned_data["account_code"].strip().lower().replace("-", "_")
        if not _CODE_RE.fullmatch(code):
            raise forms.ValidationError("Enter a valid account code.")
        return code


def find_account_view(request):
    form = FindAccountForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        label = form.cleaned_data["account_code"].replace("_", "-")
        port = request.get_host().partition(":")[2]
        host = f"{label}.{settings.TENANT_BASE_DOMAIN}" + (f":{port}" if port else "")
        scheme = "https" if request.is_secure() else "http"
        # No registry lookup here: the tenant middleware returns the same 404
        # for unknown accounts, so we don't leak which ones exist.
        return redirect(f"{scheme}://{host}/login/")
    return render(request, "users/find_account.html", {"form": form})