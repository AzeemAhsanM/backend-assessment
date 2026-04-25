"""
Management command: seed_data
Populates the database with test data for manual verification of:
  - Section 1: N+1 query demo (creates users with 200+ orders each)
  - Section 2: Job queue demo (creates email jobs)
  - Section 3: Tenant isolation demo (creates two tenants with orders)

Usage:
    python manage.py seed_data
"""

import random
from django.core.management.base import BaseCommand
from django.contrib.auth.models import User

from orders.models import Customer, Product, Order, OrderItem
from tenants.models import Tenant
from tenants.models import Order as TenantOrder
from jobs.models import EmailJob


class Command(BaseCommand):
    help = 'Seed database with test data for all sections'

    def handle(self, *args, **options):
        self.stdout.write('Seeding database...')
        self._seed_section1()
        self._seed_section3()
        self._seed_section2()
        self.stdout.write(self.style.SUCCESS('✓ Database seeded successfully'))

    def _seed_section1(self):
        """Create users with 200+ orders to demonstrate N+1 problem."""
        self.stdout.write('  Section 1: Creating orders...')

        products = []
        for i in range(1, 6):
            p, _ = Product.objects.get_or_create(
                sku=f'SKU{i:03d}',
                defaults={'name': f'Product {i}', 'price': i * 9.99}
            )
            products.append(p)

        user, _ = User.objects.get_or_create(
            username='heavyuser',
            defaults={'email': 'heavy@example.com'}
        )
        customer, _ = Customer.objects.get_or_create(user=user)

        # Create 250 orders so the N+1 problem is visible
        statuses = ['pending', 'confirmed', 'shipped', 'delivered']
        for i in range(250):
            order = Order.objects.create(
                customer=customer,
                status=random.choice(statuses),
                total_amount=random.uniform(20, 500),
            )
            for _ in range(random.randint(1, 4)):
                product = random.choice(products)
                OrderItem.objects.create(
                    order=order,
                    product=product,
                    quantity=random.randint(1, 3),
                    unit_price=product.price,
                )

        self.stdout.write(f'    Created 250 orders for user {user.username} (id={user.id})')
        self.stdout.write(f'    → Test broken:  GET /api/orders/summary/broken/{user.id}/')
        self.stdout.write(f'    → Test fixed:   GET /api/orders/summary/{user.id}/')

    def _seed_section3(self):
        """Create two tenants with separate orders."""
        self.stdout.write('  Section 3: Creating tenants...')

        tenant_a, _ = Tenant.objects.get_or_create(
            subdomain='acme', defaults={'name': 'Acme Corp'}
        )
        tenant_b, _ = Tenant.objects.get_or_create(
            subdomain='beta', defaults={'name': 'Beta Inc'}
        )

        for i in range(10):
            TenantOrder.unscoped_objects.get_or_create(
                reference=f'A-{i:03d}',
                defaults={'tenant': tenant_a, 'amount': i * 100}
            )
            TenantOrder.unscoped_objects.get_or_create(
                reference=f'B-{i:03d}',
                defaults={'tenant': tenant_b, 'amount': i * 200}
            )

        self.stdout.write(f'    Tenant A (id={tenant_a.id}): 10 orders')
        self.stdout.write(f'    Tenant B (id={tenant_b.id}): 10 orders')
        self.stdout.write(f'    → Test isolation: GET /api/orders/  with X-Tenant-ID: {tenant_a.id}')

    def _seed_section2(self):
        """Create some email jobs in various states."""
        self.stdout.write('  Section 2: Creating email jobs...')

        EmailJob.objects.bulk_create([
            EmailJob(recipient=f'user{i}@example.com',
                     subject=f'Order #{i}', body='Your order is confirmed.',
                     status=EmailJob.STATUS_QUEUED)
            for i in range(20)
        ], ignore_conflicts=True)

        self.stdout.write('    Created 20 queued email jobs')
        self.stdout.write('    → Check status: GET /api/jobs/status/')
