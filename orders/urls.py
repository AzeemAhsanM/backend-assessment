from django.urls import path
from .views import OrderSummaryBrokenView, OrderSummaryFixedView, OrderStatsView

urlpatterns = [
    # Section 1: broken endpoint (demonstrates N+1)
    path('orders/summary/broken/<int:user_id>/', OrderSummaryBrokenView.as_view(), name='orders-summary-broken'),
    # Section 1: fixed endpoint
    path('orders/summary/<int:user_id>/', OrderSummaryFixedView.as_view(), name='orders-summary'),
    # Bonus: aggregate stats
    path('orders/stats/<int:user_id>/', OrderStatsView.as_view(), name='orders-stats'),
]
