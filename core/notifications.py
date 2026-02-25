from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils import timezone

from core.models import Notification, NotificationPreference


EVENT_TO_PREFERENCE = {
    'booking_submitted': ('booking_submitted_in_app', 'booking_submitted_email'),
    'booking_status': ('booking_status_in_app', 'booking_status_email'),
    'waitlist': ('waitlist_in_app', 'waitlist_email'),
    'admin_alerts': ('admin_alerts_in_app', 'admin_alerts_email'),
    'security': ('security_in_app', 'security_email'),
}

EVENT_LABELS = {
    'booking_submitted': 'Booking Request Received',
    'booking_status': 'Booking Status Update',
    'waitlist': 'Waitlist Update',
    'admin_alerts': 'Administrative Alert',
    'security': 'Account Security Notice',
    'general': 'Notification',
}

EVENT_HINTS = {
    'booking_submitted': 'Track your request status from the Booking History page.',
    'booking_status': 'Open your Booking History page to review full booking details.',
    'waitlist': 'Your booking status may change automatically when slots become available.',
    'security': 'If this activity was not expected, contact an administrator immediately.',
}


def get_preferences(user):
    preferences, _ = NotificationPreference.objects.get_or_create(user=user)
    return preferences


def should_send_in_app(user, event_key):
    fields = EVENT_TO_PREFERENCE.get(event_key)
    if not fields:
        return True
    preference = get_preferences(user)
    return getattr(preference, fields[0], True)


def should_send_email(user, event_key):
    fields = EVENT_TO_PREFERENCE.get(event_key)
    if not fields:
        return False
    preference = get_preferences(user)
    return getattr(preference, fields[1], False)


def send_notification(
    user,
    message,
    event_key='general',
    email_subject=None,
    email_body=None,
    force_in_app=False,
    force_email=False,
    attachments=None,
):
    if not user:
        return

    if force_in_app or should_send_in_app(user, event_key):
        Notification.objects.create(
            user=user,
            message=message,
            event_type=event_key.upper(),
        )

    if (force_email or should_send_email(user, event_key)) and user.email:
        subject = email_subject or "Academic Resource System Notification"
        body = email_body or message
        event_label = EVENT_LABELS.get(event_key, EVENT_LABELS['general'])
        action_hint = EVENT_HINTS.get(event_key, '')
        full_name = user.get_full_name().strip() or user.username
        context = {
            'app_name': 'Academic Resource System',
            'full_name': full_name,
            'subject': subject,
            'event_label': event_label,
            'message_body': body,
            'action_hint': action_hint,
            'current_year': timezone.now().year,
            'support_email': getattr(settings, 'DEFAULT_FROM_EMAIL', 'noreply@ars.local'),
        }

        text_body = render_to_string('emails/notification_email.txt', context)
        html_body = render_to_string('emails/notification_email.html', context)

        mail = EmailMultiAlternatives(
            subject=subject,
            body=text_body,
            from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', 'noreply@ars.local'),
            to=[user.email],
        )
        mail.attach_alternative(html_body, 'text/html')
        for attachment in attachments or []:
            if not attachment:
                continue
            try:
                filename, content, mimetype = attachment
            except (TypeError, ValueError):
                continue
            mail.attach(filename, content, mimetype)
        mail.send(fail_silently=True)
