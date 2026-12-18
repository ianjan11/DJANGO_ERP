from django import forms
from accounting.models import Account, CompanyAccountSetting


class DefaultAccountForm(forms.ModelForm):
    class Meta:
        model = CompanyAccountSetting
        fields = ["account"]  # Keep 'key' fixed; include 'account' so it can be chosen
        widgets = {
            "account": forms.Select(attrs={"class": "form-select select2-widget"}),
        }

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company

        if "account" in self.fields:
            if company:
                qs = Account.objects.filter(company=company, is_active=True)
            else:
                qs = Account.objects.none()

            # Preserve the current account on edit even if it was later deactivated
            if self.instance and self.instance.pk and self.instance.account_id:
                qs = (qs | Account.objects.filter(pk=self.instance.account_id)).distinct()

            self.fields["account"].queryset = qs