from import_export import resources



class CompanyResource(resources.ModelResource):

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company

    def get_queryset(self):
        queryset = super().get_queryset()

        if self.company is None:
            return queryset.none()

        return queryset.filter(company=self.company)

    def before_save_instance(self, instance, row, **kwargs):
        super().before_save_instance(instance, row, **kwargs)

        if hasattr(instance, "company_id"):
            if self.company is None:
                raise ValueError("An active company is required.")
            instance.company = self.company
