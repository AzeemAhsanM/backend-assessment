import json
from django.http import JsonResponse
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator

from .tasks import batch_queue_emails
from .models import EmailJob


@method_decorator(csrf_exempt, name='dispatch')
class QueueEmailsView(View):
    """API endpoint to queue email jobs."""

    def post(self, request):
        try:
            data = json.loads(request.body)
            emails = data.get('emails', [])
            if not emails:
                return JsonResponse({'error': 'No emails provided'}, status=400)

            task = batch_queue_emails.delay(emails)
            return JsonResponse({
                'queued': len(emails),
                'task_id': task.id,
            })
        except json.JSONDecodeError:
            return JsonResponse({'error': 'Invalid JSON'}, status=400)


class JobStatusView(View):
    """Returns the status breakdown of all email jobs."""

    def get(self, request):
        from django.db.models import Count
        stats = (
            EmailJob.objects
            .values('status')
            .annotate(count=Count('id'))
        )
        return JsonResponse({'stats': list(stats)})
