from decimal import Decimal

from django import forms


class StockRevaluationForm(forms.Form):
    """Manual cost change. Not a ModelForm: Product.product_cost is editable=False and is written only
    by change_product_cost(), which also records why."""

    new_cost = forms.DecimalField(
        min_value=Decimal('0'), max_digits=14, decimal_places=4, label='New cost',
        help_text='Cost per storage unit, company currency.',
        widget=forms.NumberInput(attrs={'class': 'form-control number-input', 'step': 'any'}))
    reason = forms.CharField(
        max_length=255, label='Reason',
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Why is the cost changing?'}))

    def __init__(self, *args, product=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.product = product
        if product is not None and product.costing_method == 'fifo':
            self.fields['new_cost'].help_text = (
                'FIFO cost comes from the layers: it can only be set while the product has no stock.')

    def clean_reason(self):
        reason = (self.cleaned_data.get('reason') or '').strip()
        if not reason:
            raise forms.ValidationError('A reason is required.')
        return reason