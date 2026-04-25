"""
Celery application entry point.
"""
import os
from celery import Celery

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'artikate.settings')

app = Celery('artikate')

# Read Celery config from Django settings (all keys prefixed CELERY_)
app.config_from_object('django.conf:settings', namespace='CELERY')

# Auto-discover tasks from all INSTALLED_APPS
app.autodiscover_tasks()
