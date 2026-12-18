from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from platform_registry.models import AccountRegistry
from platform_registry.validators import account_code_validator

RESERVED_ACCOUNT_CODES = frozenset({
    "www", "api", "admin", "app", "mail", "smtp", "status", "docs", "platform"
})


class AccountSignupForm(forms.Form):
    company_name = forms.CharField(max_length=255)
    account_code = forms.CharField(max_length=30)
    admin_email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput)
    confirm_password = forms.CharField(widget=forms.PasswordInput)

    def clean_account_code(self):
        raw = self.cleaned_data["account_code"].strip().lower().replace("-", "_")
        account_code_validator(raw)

        if raw in RESERVED_ACCOUNT_CODES:
            raise forms.ValidationError("That workspace address is reserved.")

        if AccountRegistry.objects.using("default").filter(account_code=raw).exists():
            raise forms.ValidationError("That workspace address is already taken.")

        return raw

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get("password")
        confirm = cleaned.get("confirm_password")
        email = cleaned.get("admin_email", "")

        if password and confirm and password != confirm:
            self.add_error("confirm_password", "Passwords do not match.")

        if password:
            UserModel = get_user_model()
            temp_user = UserModel(email=email, username=email)
            validate_password(password, user=temp_user)

        return cleaned