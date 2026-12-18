# core/management/commands/sync_roles.py
from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from core.roles import ROLE_PERMISSIONS


def _resolve_permission(perm_label: str) -> Permission:
    app_label, codename = perm_label.split(".", 1)
    try:
        return Permission.objects.get(
            content_type__app_label=app_label,
            codename=codename,
        )
    except Permission.DoesNotExist as exc:
        raise CommandError(
            f"Permission '{perm_label}' not found. Run 'python manage.py migrate' first."
        ) from exc


class Command(BaseCommand):
    help = "Create or update standard business role Groups and their permissions."

    @transaction.atomic
    def handle(self, *args, **options):
        for role_name, perm_labels in ROLE_PERMISSIONS.items():
            group, created = Group.objects.get_or_create(name=role_name)
            permissions = [_resolve_permission(label) for label in perm_labels]
            group.permissions.set(permissions)
            action = "Created" if created else "Updated"
            self.stdout.write(
                self.style.SUCCESS(f"{action} role '{role_name}' ({len(permissions)} permissions).")
            )