from django.urls import path
from .views import QueueEmailsView, JobStatusView

urlpatterns = [
    path('jobs/queue/', QueueEmailsView.as_view(), name='queue-emails'),
    path('jobs/status/', JobStatusView.as_view(), name='job-status'),
]
