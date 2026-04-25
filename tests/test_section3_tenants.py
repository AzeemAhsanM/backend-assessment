"""
Section 3 Tests: Multi-Tenant Data Isolation
=============================================
Tests verify:
  (a) Tenant A cannot access Tenant B's data through any ORM call
  (b) Calling .objects.all() does not bypass tenant scoping
  (c) Middleware correctly sets and cleans up tenant context
  (d) No tenant context → empty queryset (fail safe, not data leak)
"""

from django.test import TestCase, RequestFactory
from django.http import HttpResponse

from tenants.models import Tenant, Order
from tenants.context import set_current_tenant, reset_tenant, get_current_tenant
from tenants.middleware import TenantMiddleware


def _dummy_view(request):
    return HttpResponse("ok")


class TenantIsolationTest(TestCase):
    """
    Core isolation tests: proves that the TenantManager prevents
    cross-tenant data access at the ORM layer.
    """

    def setUp(self):
        # Create two separate tenants
        self.tenant_a = Tenant.objects.create(name='Acme Corp', subdomain='acme')
        self.tenant_b = Tenant.objects.create(name='Beta Inc', subdomain='beta')

        # Create orders for each tenant (using unscoped_objects for setup)
        self.order_a1 = Order.unscoped_objects.create(
            tenant=self.tenant_a, reference='A-001', amount=100
        )
        self.order_a2 = Order.unscoped_objects.create(
            tenant=self.tenant_a, reference='A-002', amount=200
        )
        self.order_b1 = Order.unscoped_objects.create(
            tenant=self.tenant_b, reference='B-001', amount=300
        )

    def _set_tenant(self, tenant):
        """Helper to set tenant context in tests."""
        return set_current_tenant(tenant)

    # ── Test (a): Cross-tenant access is blocked ──────────────────

    def test_tenant_a_cannot_see_tenant_b_orders(self):
        """
        When tenant A is active, Order.objects.all() must not include
        any orders belonging to tenant B.
        """
        token = self._set_tenant(self.tenant_a)
        try:
            orders = Order.objects.all()
            order_ids = list(orders.values_list('id', flat=True))

            self.assertIn(self.order_a1.id, order_ids,
                "Tenant A should see its own order A-001")
            self.assertIn(self.order_a2.id, order_ids,
                "Tenant A should see its own order A-002")
            self.assertNotIn(self.order_b1.id, order_ids,
                "ISOLATION BREACH: Tenant A can see Tenant B's order!")
        finally:
            reset_tenant(token)

    def test_tenant_b_cannot_see_tenant_a_orders(self):
        """Symmetrical check: tenant B must not see tenant A's orders."""
        token = self._set_tenant(self.tenant_b)
        try:
            orders = Order.objects.all()
            order_ids = list(orders.values_list('id', flat=True))

            self.assertIn(self.order_b1.id, order_ids,
                "Tenant B should see its own order B-001")
            self.assertNotIn(self.order_a1.id, order_ids,
                "ISOLATION BREACH: Tenant B can see Tenant A's order!")
            self.assertNotIn(self.order_a2.id, order_ids,
                "ISOLATION BREACH: Tenant B can see Tenant A's order!")
        finally:
            reset_tenant(token)

    # ── Test (b): .objects.all() does not bypass scoping ─────────

    def test_objects_all_is_tenant_scoped(self):
        """
        Order.objects.all() is the most basic ORM call.
        It MUST be scoped — this tests the core Manager guarantee.
        """
        token = self._set_tenant(self.tenant_a)
        try:
            all_orders = Order.objects.all()
            # Should only return tenant A's 2 orders, not all 3
            self.assertEqual(all_orders.count(), 2,
                f"Order.objects.all() returned {all_orders.count()} orders "
                f"instead of 2 — scoping is bypassed!")
        finally:
            reset_tenant(token)

    def test_objects_filter_is_tenant_scoped(self):
        """Even .filter() on a specific ID should be tenant-scoped."""
        token = self._set_tenant(self.tenant_a)
        try:
            # Tenant A tries to access tenant B's order by ID
            result = Order.objects.filter(id=self.order_b1.id)
            self.assertEqual(result.count(), 0,
                "ISOLATION BREACH: .filter(id=B_order_id) returned results "
                "for tenant A!")
        finally:
            reset_tenant(token)

    def test_objects_get_raises_for_cross_tenant(self):
        """
        .get() with another tenant's ID must raise DoesNotExist.
        It must NEVER return another tenant's data.
        """
        token = self._set_tenant(self.tenant_a)
        try:
            with self.assertRaises(Order.DoesNotExist,
                msg="ISOLATION BREACH: .get() returned another tenant's order"):
                Order.objects.get(id=self.order_b1.id)
        finally:
            reset_tenant(token)

    def test_no_tenant_context_returns_empty_queryset(self):
        """
        When no tenant is set (e.g., management commands, startup),
        Order.objects.all() should return empty — not all records.
        This is the safe default: no data, not all data.
        """
        # Ensure no tenant is set
        token = set_current_tenant(None)
        try:
            orders = Order.objects.all()
            self.assertEqual(orders.count(), 0,
                "Without tenant context, queryset should be empty (safe default). "
                f"Got {orders.count()} records — potential data leak!")
        finally:
            reset_tenant(token)

    def test_unscoped_objects_bypasses_for_admin_use(self):
        """
        unscoped_objects is available for admin/system use.
        Should return all records across all tenants.
        """
        token = self._set_tenant(self.tenant_a)
        try:
            all_orders = Order.unscoped_objects.all()
            self.assertEqual(all_orders.count(), 3,
                "unscoped_objects should return all 3 orders across tenants")
        finally:
            reset_tenant(token)


# ── Middleware Tests ──────────────────────────────────────────────

class TenantMiddlewareTest(TestCase):
    """Tests that middleware correctly binds and cleans up tenant context."""

    def setUp(self):
        self.factory = RequestFactory()
        self.tenant = Tenant.objects.create(name='Test Co', subdomain='testco')
        self.middleware = TenantMiddleware(get_response=_dummy_view)

    def test_middleware_sets_tenant_from_id_header(self):
        """X-Tenant-ID header should resolve and set the correct tenant."""
        captured_tenant = {}

        def view_that_captures_tenant(request):
            captured_tenant['tenant'] = get_current_tenant()
            return HttpResponse("ok")

        middleware = TenantMiddleware(get_response=view_that_captures_tenant)
        request = self.factory.get('/', HTTP_X_TENANT_ID=str(self.tenant.id))
        middleware(request)

        self.assertEqual(captured_tenant['tenant'], self.tenant,
            "Middleware should set tenant from X-Tenant-ID header")

    def test_middleware_sets_tenant_from_subdomain_header(self):
        """X-Tenant-Subdomain header should resolve and set the correct tenant."""
        captured_tenant = {}

        def view_that_captures_tenant(request):
            captured_tenant['tenant'] = get_current_tenant()
            return HttpResponse("ok")

        middleware = TenantMiddleware(get_response=view_that_captures_tenant)
        request = self.factory.get('/', HTTP_X_TENANT_SUBDOMAIN='testco')
        middleware(request)

        self.assertEqual(captured_tenant['tenant'], self.tenant)

    def test_middleware_cleans_up_context_after_request(self):
        """
        After the request, the tenant context must be reset to None.
        Without cleanup, the next request on the same thread/coroutine
        would inherit the previous request's tenant — a security breach.
        """
        request = self.factory.get('/', HTTP_X_TENANT_ID=str(self.tenant.id))
        self.middleware(request)

        # After middleware completes, context should be clean
        current = get_current_tenant()
        self.assertIsNone(current,
            "Tenant context was not cleaned up after request! "
            "Next request on this thread could inherit wrong tenant.")

    def test_middleware_cleans_up_even_on_view_exception(self):
        """Context cleanup must happen even if the view raises an exception."""
        def crashing_view(request):
            raise ValueError("Simulated view crash")

        middleware = TenantMiddleware(get_response=crashing_view)
        request = self.factory.get('/', HTTP_X_TENANT_ID=str(self.tenant.id))

        with self.assertRaises(ValueError):
            middleware(request)

        # Even after exception, context must be clean
        current = get_current_tenant()
        self.assertIsNone(current,
            "Tenant context leaked after view exception!")

    def test_middleware_no_header_sets_no_tenant(self):
        """Request with no tenant headers should result in None tenant."""
        captured_tenant = {'tenant': 'NOT_SET'}

        def view_that_captures_tenant(request):
            captured_tenant['tenant'] = get_current_tenant()
            return HttpResponse("ok")

        middleware = TenantMiddleware(get_response=view_that_captures_tenant)
        request = self.factory.get('/')  # No tenant headers
        middleware(request)

        self.assertIsNone(captured_tenant['tenant'],
            "No tenant header should result in None tenant context")


# ── Context Variable Tests ────────────────────────────────────────

class TenantContextVarTest(TestCase):
    """Tests that contextvars work correctly for tenant binding."""

    def test_set_and_get_tenant(self):
        tenant = Tenant.objects.create(name='Context Test', subdomain='ctxtest')
        token = set_current_tenant(tenant)
        try:
            self.assertEqual(get_current_tenant(), tenant)
        finally:
            reset_tenant(token)

    def test_reset_restores_previous_value(self):
        """reset_tenant(token) restores the exact previous state."""
        # Initially no tenant
        self.assertIsNone(get_current_tenant())

        tenant = Tenant.objects.create(name='Temp Tenant', subdomain='temp')
        token = set_current_tenant(tenant)
        self.assertEqual(get_current_tenant(), tenant)

        reset_tenant(token)
        # Should be back to None
        self.assertIsNone(get_current_tenant())
