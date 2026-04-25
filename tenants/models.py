from django.db import models
from .managers import TenantManager


class Tenant(models.Model):
    """Represents a SaaS client (company/organization)."""
    name = models.CharField(max_length=200)
    subdomain = models.CharField(max_length=100, unique=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Tenant({self.subdomain})"


class Order(models.Model):
    """
    Tenant-scoped order model.
    Uses TenantManager so Order.objects.all() is automatically filtered
    to the current tenant — developers cannot forget the filter.
    """
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name='orders')
    reference = models.CharField(max_length=100)
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    # ✅ Replace default manager with our tenant-scoped manager
    objects = TenantManager()

    # unscoped_objects gives raw access — for internal/admin use only
    # This should NEVER be exposed through public-facing APIs
    unscoped_objects = models.Manager()

    class Meta:
        indexes = [models.Index(fields=['tenant', 'created_at'])]

    def __str__(self):
        return f"Order({self.reference}, tenant={self.tenant_id})"
