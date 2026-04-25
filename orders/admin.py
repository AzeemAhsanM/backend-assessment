from django.contrib import admin
from .models import Customer, Product, Order, OrderItem


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    raw_id_fields = ['product']


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ['id', 'customer', 'status', 'total_amount', 'created_at']
    list_select_related = ['customer__user']   # avoids N+1 in admin list view
    list_filter = ['status']
    search_fields = ['customer__user__username']
    inlines = [OrderItemInline]
    show_full_result_count = False  # avoids slow COUNT(*) on large tables


admin.site.register(Customer)
admin.site.register(Product)
