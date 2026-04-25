"""
Section 1 Tests: N+1 Query Problem
====================================
Tests verify that:
  - The broken view fires many queries (demonstrates the N+1 problem)
  - The fixed view fires a constant small number of queries
  - Query count does NOT grow with number of orders (O(1) vs O(n))
"""

from django.test import TestCase, RequestFactory
from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import override_settings

from orders.models import Customer, Product, Order, OrderItem
from orders.views import OrderSummaryBrokenView, OrderSummaryFixedView


def count_queries(func, *args, **kwargs):
    """Helper: run func and return (result, query_count)."""
    from django.test.utils import CaptureQueriesContext
    with CaptureQueriesContext(connection) as ctx:
        result = func(*args, **kwargs)
    return result, len(ctx.captured_queries)


class OrderSummaryN1Test(TestCase):
    """
    Proves the N+1 problem exists in the broken view and is absent
    in the fixed view.
    """

    def setUp(self):
        self.factory = RequestFactory()

        # Create test user and customer
        self.user = User.objects.create_user(
            username='testuser', password='pass123'
        )
        self.customer = Customer.objects.create(user=self.user)

        # Create products
        self.products = [
            Product.objects.create(name=f'Product {i}', price=10 * i, sku=f'SKU{i}')
            for i in range(1, 6)
        ]

        # Create 50 orders with 3 items each
        self._create_orders(50)

    def _create_orders(self, count):
        """Create `count` orders with items for self.customer."""
        for i in range(count):
            order = Order.objects.create(
                customer=self.customer,
                status='confirmed',
                total_amount=100 + i,
            )
            for j in range(3):
                product = self.products[j % len(self.products)]
                OrderItem.objects.create(
                    order=order,
                    product=product,
                    quantity=1,
                    unit_price=product.price,
                )

    def test_broken_view_fires_many_queries(self):
        """
        The broken view should fire 1 + N + N queries for N orders.
        For 50 orders we expect ~100+ queries (clearly broken).
        """
        request = self.factory.get(f'/api/orders/summary/broken/{self.user.id}/')
        _, query_count = count_queries(
            OrderSummaryBrokenView.as_view(), request, user_id=self.user.id
        )
        # With 50 orders: expect >> 50 queries (N+1 pattern)
        self.assertGreater(
            query_count, 50,
            f"Expected broken view to fire >50 queries, got {query_count}. "
            "The N+1 problem should be visible here."
        )
        print(f"\n[BROKEN] Query count for 50 orders: {query_count}")

    def test_fixed_view_fires_constant_queries(self):
        """
        The fixed view should fire a small constant number of queries
        regardless of how many orders exist. We expect ≤ 5 queries.
        """
        request = self.factory.get(f'/api/orders/summary/{self.user.id}/')
        _, query_count = count_queries(
            OrderSummaryFixedView.as_view(), request, user_id=self.user.id
        )
        self.assertLessEqual(
            query_count, 5,
            f"Fixed view fired {query_count} queries for 50 orders. "
            "Expected ≤ 5 (select_related + prefetch_related)."
        )
        print(f"\n[FIXED] Query count for 50 orders: {query_count}")

    def test_query_count_does_not_grow_with_orders(self):
        """
        Add 100 more orders and verify the fixed view query count stays the same.
        This proves O(1) query complexity vs the broken view's O(n).
        """
        # Get baseline query count with 50 orders
        request = self.factory.get(f'/api/orders/summary/{self.user.id}/')
        _, count_50 = count_queries(
            OrderSummaryFixedView.as_view(), request, user_id=self.user.id
        )

        # Add 100 more orders (now 150 total)
        self._create_orders(100)

        request = self.factory.get(f'/api/orders/summary/{self.user.id}/')
        _, count_150 = count_queries(
            OrderSummaryFixedView.as_view(), request, user_id=self.user.id
        )

        self.assertEqual(
            count_50, count_150,
            f"Query count changed when orders increased: "
            f"{count_50} (50 orders) vs {count_150} (150 orders). "
            "The fixed view should be O(1) in query count."
        )
        print(f"\n[SCALE TEST] 50 orders: {count_50} queries | 150 orders: {count_150} queries")

    def test_broken_vs_fixed_query_ratio(self):
        """Broken view should use significantly more queries than fixed view."""
        request_broken = self.factory.get(f'/api/orders/summary/broken/{self.user.id}/')
        request_fixed = self.factory.get(f'/api/orders/summary/{self.user.id}/')

        _, broken_count = count_queries(
            OrderSummaryBrokenView.as_view(), request_broken, user_id=self.user.id
        )
        _, fixed_count = count_queries(
            OrderSummaryFixedView.as_view(), request_fixed, user_id=self.user.id
        )

        self.assertGreater(broken_count, fixed_count * 10,
            f"Expected broken ({broken_count}) to be 10x more than fixed ({fixed_count})")
        print(f"\n[RATIO] Broken: {broken_count} | Fixed: {fixed_count} | "
              f"Improvement: {broken_count / max(fixed_count, 1):.1f}x")
