"""
Section 3: Tenant Middleware
"""

import logging
from .models import Tenant
from .context import set_current_tenant, reset_tenant

logger = logging.getLogger(__name__)


class TenantMiddleware:
    """
    Django middleware that sets tenant context for each request.

    Supports:
      - X-Tenant-ID: <id> header (numeric tenant PK)
      - X-Tenant-Subdomain: <slug> header
      - Subdomain extraction from HOST header
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tenant = self._resolve_tenant(request)
        token = set_current_tenant(tenant)

        try:
            response = self.get_response(request)
        finally:
            # ALWAYS reset — even if view raises an exception
            reset_tenant(token)

        return response

    def _resolve_tenant(self, request) -> 'Tenant | None':
        """
        Try each strategy in order to resolve the tenant.
        Returns None if no tenant can be identified (handled as 'no scope').
        """
        tenant = (
            self._from_tenant_id_header(request)
            or self._from_subdomain_header(request)
            or self._from_host_subdomain(request)
        )

        if tenant is None:
            logger.debug("No tenant resolved for request: %s", request.path)

        return tenant

    def _from_tenant_id_header(self, request) -> 'Tenant | None':
        """
        Strategy 1: X-Tenant-ID: 42
        Fastest — direct PK lookup. Good for internal API calls.
        """
        tenant_id = request.META.get('HTTP_X_TENANT_ID')
        if not tenant_id:
            return None
        try:
            return Tenant.objects.get(id=int(tenant_id), is_active=True)
        except (Tenant.DoesNotExist, ValueError):
            return None

    def _from_subdomain_header(self, request) -> 'Tenant | None':
        """
        Strategy 2: X-Tenant-Subdomain: acme
        Used by API clients that know the subdomain but not the PK.
        """
        subdomain = request.META.get('HTTP_X_TENANT_SUBDOMAIN')
        if not subdomain:
            return None
        try:
            return Tenant.objects.get(subdomain=subdomain, is_active=True)
        except Tenant.DoesNotExist:
            return None

    def _from_host_subdomain(self, request) -> 'Tenant | None':
        """
        Strategy 3: Extract subdomain from HOST header.
        acme.example.com → subdomain = 'acme'
        """
        host = request.get_host().split(':')[0]   # strip port
        parts = host.split('.')

        # Need at least subdomain.domain.tld (3 parts)
        if len(parts) < 3:
            return None

        subdomain = parts[0]

        # Skip common non-tenant subdomains
        if subdomain in ('www', 'api', 'admin', 'mail'):
            return None

        try:
            return Tenant.objects.get(subdomain=subdomain, is_active=True)
        except Tenant.DoesNotExist:
            return None
