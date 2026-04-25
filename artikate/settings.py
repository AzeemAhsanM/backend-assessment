"""
Django settings for Artikate Studio Backend Assessment
"""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = 'django-insecure-assessment-key-change-in-production'

DEBUG = True

ALLOWED_HOSTS = ['*']

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    # Third-party
    'silk',
    'django_celery_results',
    # Our apps
    'orders',
    'tenants',
    'jobs',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    # django-silk profiler (Section 1)
    'silk.middleware.SilkyMiddleware',
    # Tenant isolation middleware (Section 3)
    'tenants.middleware.TenantMiddleware',
]

ROOT_URLCONF = 'artikate.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'artikate.wsgi.application'

# Database — SQLite for simplicity (swap to PostgreSQL in production)
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

# Redis — used by Celery and rate limiter
REDIS_URL = 'redis://localhost:6379/0'

# Celery configuration (Section 2)
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = 'django-db'          # Stores results in Django DB
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = 'UTC'

# Redis still has the task and another worker can pick it up.
CELERY_TASK_ACKS_LATE = True

# If worker dies while executing, put the task back in the queue
CELERY_TASK_REJECT_ON_WORKER_LOST = True

# Rate limit: 200 emails per minute (Section 2)
EMAIL_RATE_LIMIT = 200
EMAIL_RATE_WINDOW = 60  # seconds

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

STATIC_URL = '/static/'

# Silk profiler settings
SILKY_PYTHON_PROFILER = True
SILKY_ANALYZE_QUERIES = True
