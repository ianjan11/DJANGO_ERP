from decimal import Decimal

from django import forms

from inventory.forms.stock_operation_form import selectable_locations
from inventory.models import StockLocation, StockQuant, Product, StockLot
from django.forms import formset_factory, BaseFormSet



def selectable_product(company):
    if not company:
        return Product.objects.none()

    return Product.objects.filter(company=company)


class OpeningStockForm(forms.Form):

    product = forms.ModelChoiceField(
        queryset=Product.objects.none(),
        required=True,
        empty_label="Select Product",
        widget=forms.Select(
            attrs={"class": "form-select form-select-sm select2-widget"}
        ),
    )

    location = forms.ModelChoiceField(
        queryset=StockLocation.objects.none(),
        required=True,
        empty_label="Select New Bin / Location",
        widget=forms.Select(
            attrs={"class": "form-select form-select-sm select2-widget"}
        ),
    )

    lot = forms.ModelChoiceField(
        queryset=StockLot.objects.none(),
        required=False,
        empty_label="Select Lot",
        widget=forms.Select(
            attrs={"class": "form-select form-select-sm select2-widget"}
        ),
    )

    counted_quantity = forms.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.01"),
        required=True,
        widget=forms.NumberInput(
            attrs={
                "class": "form-control form-control-sm text-end fw-bold",
                "step": "any",
            }
        ),
    )

    opening_cost = forms.DecimalField(
        max_digits=14,
        decimal_places=4,
        min_value=Decimal("0.0001"),
        required=True,
        label="Opening Cost",
        help_text="Cost per storage unit, in company currency. Must be greater than zero.",
        widget=forms.NumberInput(attrs={
            "class": "form-control number-input",
            "step": "0.0001",
            "min": "0.0001",
        }),
    )

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)

        self.company = company

        if company:
            self.fields["product"].queryset = selectable_product(company)

            self.fields["location"].queryset = (
                selectable_locations(company)
                .filter(usage=StockLocation.Usage.INTERNAL)
                .order_by("complete_name")
            )

            # Assumes StockLot has a company field.
            self.fields["lot"].queryset = StockLot.objects.filter(
                company=company
            )

    def clean(self):
        cleaned_data = super().clean()

        product = cleaned_data.get("product")
        location = cleaned_data.get("location")
        lot = cleaned_data.get("lot")
        quantity = cleaned_data.get("counted_quantity")
        cost = cleaned_data.get("opening_cost")

        if not self.company:
            raise forms.ValidationError("An active company is required.")

        if quantity is not None and quantity <= Decimal("0"):
            self.add_error(
                "counted_quantity",
                "Opening quantity must be greater than zero."
            )


        if cost is not None and cost <= Decimal("0"):
            self.add_error(
                "opening_cost",
                "Opening cost must be greater than zero."
            )

        # Defensive company and location validation.
        if product and product.company_id != self.company.id:
            self.add_error("product", "Invalid product for this company.")

        if location and location.company_id != self.company.id:
            self.add_error("location", "Invalid location for this company.")

        return cleaned_data




class OpeningStockBaseFormSet(BaseFormSet):

    def __init__(self, *args, company=None, **kwargs):
        self.company = company
        super().__init__(*args, **kwargs)

    def get_form_kwargs(self, index):
        kwargs = super().get_form_kwargs(index)
        kwargs["company"] = self.company
        return kwargs


OpeningStockFormSet = formset_factory(
    OpeningStockForm,
    formset=OpeningStockBaseFormSet,
    extra=1,
    can_delete=True,
    max_num=500,
    validate_max=True,
)