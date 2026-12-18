from django import forms

from accounting.models import Journal
from accounting.models.company_accounts import CompanyJournalSetting


class DefaultJournalForm(forms.ModelForm):
    class Meta:
        model = CompanyJournalSetting
        fields = ["journal"]  # Keep 'key' fixed; include 'journal' so it can be chosen
        widgets = {
            "journal": forms.Select(attrs={
                "class": "form-select select2-widget"
            }),
        }

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company

        if "journal" in self.fields:
            if company:
                qs = Journal.objects.filter(company=company)
            else:
                qs = Journal.objects.none()

            # Preserve the current journal on edit.
            if self.instance and self.instance.pk and self.instance.journal_id:
                qs = (
                    qs | Journal.objects.filter(
                        pk=self.instance.journal_id
                    )
                ).distinct()

            self.fields["journal"].queryset = qs
