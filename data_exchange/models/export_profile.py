from django.conf import settings
from django.db import models


class ExportProfile(models.Model):

    company = models.ForeignKey(
        "core.Company",
        on_delete=models.CASCADE,
        related_name="export_profiles",
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="export_profiles",
    )

    name = models.CharField(max_length=100)

    resource_key = models.CharField(max_length=100)

    fields = models.JSONField(default=list)

    file_format = models.CharField(
        max_length=10,
        default="xlsx",
        choices=[
            ("xlsx", "Excel"),
            ("csv", "CSV"),
        ],
    )

    is_default = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["company", "user", "resource_key", "name"],
                name="unique_user_export_profile",
            )
        ]

    def __str__(self):
        return self.name
