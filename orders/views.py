"""
Section 1: Diagnose a Broken System
====================================

ROOT CAUSE: N+1 Query Problem
- Category: ORM misconfiguration / missing select_related
- Why now? The deployment likely increased the avg orders per user
  (e.g., older data was archived before, now it's included),
  making the O(n) query pattern cross the timeout threshold.

FIX: Use select_related() to JOIN related tables in a SINGLE query
     instead of one query per order.
"""

import json
from django.http import JsonResponse
from django.views import View
from django.db.models import Sum, Count, Prefetch
from silk.profiling.profiler import silk_profile

from .models import Order, OrderItem


# ─────────────────────────────────────────────
# BROKEN VIEW — demonstrates the N+1 problem
# ─────────────────────────────────────────────

class OrderSummaryBrokenView(View):
    """
    BROKEN: This view triggers N+1 queries.

    For a user with 200 orders:
      - 1 query to fetch all orders
      - 1 query per order to fetch customer  → 200 queries
      - 1 query per order to fetch items     → 200 queries
      Total: ~401 queries for 200 orders → times out at scale
    """

    @silk_profile(name='orders_summary_BROKEN')
    def get(self, request, user_id):
        # Query 1: fetch orders (good so far)
        orders = Order.objects.filter(customer__user_id=user_id)

        result = []
        for order in orders:
            # ❌ BAD: Each access to order.customer fires a NEW SQL query
            # because Django didn't JOIN the customer table above.
            # Django's ORM is lazy — it only fetches related data when accessed.
            customer_name = order.customer.user.username   # Query 2, 3, 4...N

            # ❌ BAD: Each .items.all() fires another query
            items = order.items.all()                       # Query N+1, N+2...
            item_count = items.count()                      # Yet another query!

            result.append({
                'order_id': order.id,
                'customer': customer_name,
                'status': order.status,
                'total': str(order.total_amount),
                'item_count': item_count,
            })

        return JsonResponse({'orders': result, 'count': len(result)})


# ─────────────────────────────────────────────
# FIXED VIEW — single efficient query
# ─────────────────────────────────────────────

class OrderSummaryFixedView(View):

    @silk_profile(name='orders_summary_FIXED')
    def get(self, request, user_id):
        # ✅ GOOD: select_related performs a SQL JOIN for customer and user
        # ✅ GOOD: prefetch_related fetches all items in one IN query
        # ✅ GOOD: annotate adds item count via GROUP BY in the same query
        orders = (
            Order.objects
            .filter(customer__user_id=user_id)
            .select_related('customer__user')           # JOIN: order → customer → user
            .prefetch_related('items__product')         # Prefetch all items + their products
            .annotate(item_count=Count('items'))        # COUNT in SQL, not Python loop
            .order_by('-created_at')
        )

        result = []
        for order in orders:
            # ✅ No query fired — data already in memory from select_related JOIN
            customer_name = order.customer.user.username

            # ✅ No query fired — annotated value from GROUP BY
            count = order.item_count

            # ✅ No query fired — prefetch_related already loaded items
            items_detail = [
                {
                    'product': item.product.name,
                    'qty': item.quantity,
                    'price': str(item.unit_price),
                }
                for item in order.items.all()   # uses prefetch cache
            ]

            result.append({
                'order_id': order.id,
                'customer': customer_name,
                'status': order.status,
                'total': str(order.total_amount),
                'item_count': count,
                'items': items_detail,
            })

        return JsonResponse({'orders': result, 'count': len(result)})


# ─────────────────────────────────────────────
# SUMMARY STATS VIEW (bonus — aggregate query)
# ─────────────────────────────────────────────

class OrderStatsView(View):
    """
    Returns aggregate stats for a user using database-level aggregation.
    All computation happens in SQL — Django never loads individual order
    objects into Python memory.
    """

    @silk_profile(name='orders_stats')
    def get(self, request, user_id):
        stats = (
            Order.objects
            .filter(customer__user_id=user_id)
            .aggregate(
                total_orders=Count('id'),
                total_spent=Sum('total_amount'),
            )
        )

        by_status = (
            Order.objects
            .filter(customer__user_id=user_id)
            .values('status')
            .annotate(count=Count('id'))
            .order_by('status')
        )

        return JsonResponse({
            'user_id': user_id,
            'total_orders': stats['total_orders'] or 0,
            'total_spent': str(stats['total_spent'] or 0),
            'by_status': list(by_status),
        })
