from django import forms


class MoneyInput(forms.TextInput):
    template_name = "django/forms/widgets/text.html"

    def __init__(self, attrs=None):
        default_attrs = {
            "class": "form-control money-input",
            "inputmode": "decimal",
            "autocomplete": "off",
        }

        if attrs:
            default_attrs.update(attrs)

        super().__init__(attrs=default_attrs)