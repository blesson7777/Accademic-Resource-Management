from functools import wraps

from django.http import JsonResponse
from django.utils import timezone

from core.models import APIToken


def get_user_from_api_token(request):
    auth_header = request.headers.get('Authorization', '')
    if not auth_header.startswith('Token '):
        return None

    token_key = auth_header.split(' ', 1)[1].strip()
    if not token_key:
        return None

    token = APIToken.objects.select_related('user').filter(key=token_key).first()
    if not token:
        return None
    if not token.user.is_active:
        return None

    token.last_used_at = timezone.now()
    token.save(update_fields=['last_used_at'])
    return token.user


def api_auth_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if request.user.is_authenticated:
            request.api_user = request.user
            return view_func(request, *args, **kwargs)

        token_user = get_user_from_api_token(request)
        if not token_user:
            return JsonResponse(
                {
                    'detail': 'Authentication required. Use session auth or Authorization: Token <token>.',
                },
                status=401,
            )

        request.api_user = token_user
        return view_func(request, *args, **kwargs)

    return _wrapped
