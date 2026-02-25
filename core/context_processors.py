from django.contrib.auth.models import User
from .models import Notification
from booking.models import Booking

def pending_requests_count(request):
    if request.user.is_authenticated and request.user.is_staff and request.user.is_superuser:
        return {
            'pending_users_count': User.objects.filter(
                is_active=False,
                profile__is_banned=False,
                profile__is_deleted=False
            ).count()
        }
    return {}

def unread_notifications_count(request):
    if request.user.is_authenticated:
        return {
            'unread_notifications_count': Notification.objects.filter(user=request.user, is_read=False).count()
        }
    return {}

def pending_bookings_count(request):
    if request.user.is_authenticated and request.user.is_staff and request.user.is_superuser:
        return {
            'pending_bookings_count': Booking.objects.filter(status__in=['PENDING', 'WAITLIST']).count()
        }
    return {}
