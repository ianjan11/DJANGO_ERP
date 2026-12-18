from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import models

class CompanyMembership(models.Model):
    user = models.ForeignKey(
        "users.User",
        on_delete=models.CASCADE,
        related_name="company_memberships",
    )
    
    company = models.ForeignKey(
        "core.Company",
        on_delete=models.PROTECT,
        related_name="memberships",
    )

    roles = models.ManyToManyField(
        "auth.Group",
        blank=True,
        related_name="company_memberships",
        help_text="Roles granted to this user within this specific company.",
    )

    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "company"],
                name="unique_user_company_membership",
            )
        ]

        permissions = [
            ("can_manage_company_members", "Can manage company members"),
            ("can_assign_company_roles", "Can assign roles to company members"),
            ("can_deactivate_company_members", "Can deactivate company members"),
        ]


    def get_all_permissions(self) -> set[str]:
        if not self.is_active:
            return set()
        if not hasattr(self, "_cached_perm_set"):
            rows = (
                self.roles.filter(is_active=True)
                if hasattr(Group, "is_active")
                else self.roles.all()
            ).values_list(
                "permissions__content_type__app_label",
                "permissions__codename",
            )
            self._cached_perm_set = {
                f"{app_label}.{codename}"
                for app_label, codename in rows
                if app_label and codename
            }
        return self._cached_perm_set

    def has_perm(self, perm_label: str) -> bool:
        if not self.is_active:
            return False
        if self.user.is_superuser:
            return True
        if "." not in perm_label:
            raise ValidationError(f"Invalid permission label '{perm_label}'. Expected 'app.codename'.")
        return perm_label in self.get_all_permissions()

    def __str__(self):
        return f"{self.user} - {self.company.name}"