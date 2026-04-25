"""
Section 3: TenantManager — Automatic Query Scoping
"""

from django.db import models


class TenantQuerySet(models.QuerySet):
    """
    Custom QuerySet that adds tenant-aware helper methods.
    Returned by TenantManager so chaining works:
    Order.objects.active().filter(amount__gt=0)
    """

    def active(self):
        """Filter to non-deleted records (example of chainable helper)."""
        return self.filter()  # extend with soft-delete field if needed


class TenantManager(models.Manager):
    """
    Custom Manager that automatically scopes all queries to the
    current tenant stored in contextvars.

    This is set as the default manager on tenant-aware models.
    Developers call Order.objects.all() and get ONLY their tenant's data.
    """

    def get_queryset(self):
        """
        Override the base queryset to add tenant filtering.

        Called by every ORM operation: .all(), .filter(), .get(), .count(), etc.
        The filter is applied at the queryset level — it cannot be removed
        by the caller without explicitly using unscoped_objects.
        """
        from .context import get_current_tenant

        # Import here to avoid circular imports at module load time
        base_qs = TenantQuerySet(self.model, using=self._db)

        tenant = get_current_tenant()

        if tenant is None:
            # No tenant in context — return empty queryset.
            # This is safer than returning all data (which would be a breach).
            # Management commands and Celery tasks should use unscoped_objects.
            return base_qs.none()

        return base_qs.filter(tenant=tenant)

    def get_by_natural_key(self, reference):
        """Support natural key lookups (optional, for fixtures)."""
        return self.get(reference=reference)
