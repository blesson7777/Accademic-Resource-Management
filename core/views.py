import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import User
from django.core.mail import EmailMultiAlternatives
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.audit import log_audit
from core.notifications import send_notification
from .forms import (
    FacultyRegisterForm,
    NotificationPreferenceForm,
    OTPVerificationForm,
    PasswordResetRequestForm,
    PasswordResetSetPasswordForm,
    ProfileUpdateForm,
    StudentRegisterForm,
)
from .models import APIToken, Department, Notification, NotificationPreference, PasswordResetOTP, Profile, Semester
from booking.models import Booking

PASSWORD_RESET_OTP_EXPIRY_MINUTES = 10
PASSWORD_RESET_OTP_MAX_ATTEMPTS = 5
PASSWORD_RESET_OTP_RESEND_COOLDOWN_SECONDS = 60
PASSWORD_RESET_EMAIL_SESSION_KEY = 'password_reset_email'
PASSWORD_RESET_VERIFIED_USER_SESSION_KEY = 'password_reset_verified_user_id'


def _generate_password_reset_otp():
    return f"{secrets.randbelow(900000) + 100000}"


def _mask_email(email):
    if '@' not in email:
        return email

    local_part, domain = email.split('@', 1)
    if len(local_part) <= 2:
        masked_local = local_part[0] + '*' * (len(local_part) - 1)
    else:
        masked_local = local_part[:2] + '*' * (len(local_part) - 2)
    return f"{masked_local}@{domain}"


def _clear_password_reset_session(request):
    request.session.pop(PASSWORD_RESET_EMAIL_SESSION_KEY, None)
    request.session.pop(PASSWORD_RESET_VERIFIED_USER_SESSION_KEY, None)


def _send_password_reset_otp_email(user, otp_code, request):
    full_name = user.get_full_name().strip() or user.username
    context = {
        'app_name': 'Academic Resource System',
        'full_name': full_name,
        'otp_code': otp_code,
        'expiry_minutes': PASSWORD_RESET_OTP_EXPIRY_MINUTES,
        'host_name': request.get_host(),
        'current_year': timezone.now().year,
        'support_email': settings.DEFAULT_FROM_EMAIL,
    }

    subject = 'Academic Resource System Password Reset OTP'
    text_body = render_to_string('emails/password_reset_otp_email.txt', context)
    html_body = render_to_string('emails/password_reset_otp_email.html', context)

    message = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[user.email],
    )
    message.attach_alternative(html_body, 'text/html')
    message.send(fail_silently=False)


def register(request):
    if request.method == 'POST':
        form_type = request.POST.get('form_type', 'student') # Get from POST data
        if form_type == 'faculty':
            form_class = FacultyRegisterForm
        else:
            form_class = StudentRegisterForm
        form = form_class(request.POST)
        if form.is_valid():
            user = form.save()
            username = user.username # Get username from the saved user object
            
            # Create notification for the newly registered user (optional, can be removed if not needed)
            # Notification.objects.create(
            #    user=user,
            #    message="Your registration request has been submitted and is awaiting admin approval."
            # )

            # Create notifications for all active admins about new user registration
            admins = User.objects.filter(is_staff=True, is_superuser=True, is_active=True)
            for admin_user in admins:
                send_notification(
                    admin_user,
                    event_key='admin_alerts',
                    message=f"New user '{username}' has registered and is awaiting approval.",
                )

            log_audit(
                action='user.registered',
                actor=user,
                details=f"username={username};role={'faculty' if form_type == 'faculty' else 'student'}",
                request=request,
            )

            messages.success(request, f'Account created for {username}! You can now log in after admin approval.')
            return redirect('login')
        else:
            # If form is not valid, add errors to Django messages
            for field, errors in form.errors.items():
                for error in errors:
                    if field == '__all__': # Non-field errors
                        messages.error(request, f"Error: {error}")
                    else:
                        messages.error(request, f"{form.fields.get(field).label or field}: {error}") # Added .get() and fallback to field name
    else: # GET request
        form_type = request.GET.get('form_type', 'student')
        if form_type == 'faculty':
            form_class = FacultyRegisterForm
        else:
            form_class = StudentRegisterForm
        form = form_class()
        
    return render(request, 'users/register.html', {
        'form': form,
        'form_type': form_type,
    })

def semesters_by_department(request):
    department_id = request.GET.get('department_id')
    if not department_id:
        return JsonResponse({'semesters': []})

    try:
        department_id = int(department_id)
    except (TypeError, ValueError):
        return JsonResponse({'semesters': []})

    department = Department.objects.filter(id=department_id, is_active=True).first()
    if not department:
        return JsonResponse({'semesters': []})

    # Backfill semester rows for older departments so dropdown loading does not fail.
    if department.total_semesters and not department.semesters.exists():
        department.sync_semesters()

    semesters = Semester.objects.filter(
        department=department,
        is_active=True,
    ).order_by('number').values('id', 'name', 'number')

    return JsonResponse({'semesters': list(semesters)})


def forgot_password(request):
    if request.user.is_authenticated:
        return redirect('dashboard')

    initial_email = request.session.get(PASSWORD_RESET_EMAIL_SESSION_KEY, '')
    if request.method == 'GET':
        query_email = (request.GET.get('email') or '').strip()
        if query_email:
            initial_email = query_email

    form = PasswordResetRequestForm(request.POST or None, initial={'email': initial_email})

    if request.method == 'POST' and form.is_valid():
        email = form.cleaned_data['email'].strip().lower()
        request.session[PASSWORD_RESET_EMAIL_SESSION_KEY] = email
        request.session.pop(PASSWORD_RESET_VERIFIED_USER_SESSION_KEY, None)

        user = User.objects.filter(email__iexact=email).first()
        if not user:
            messages.error(request, "No registered account found with that email address.")
            return render(request, 'users/forgot_password.html', {'form': form})

        if not user.is_active:
            messages.error(request, "This account is inactive. Please contact the administrator.")
            return render(request, 'users/forgot_password.html', {'form': form})

        now = timezone.now()
        current_otp = PasswordResetOTP.objects.filter(
            user=user,
            is_used=False,
            expires_at__gt=now,
        ).order_by('-created_at').first()

        if current_otp:
            elapsed_seconds = int((now - current_otp.created_at).total_seconds())
            if elapsed_seconds < PASSWORD_RESET_OTP_RESEND_COOLDOWN_SECONDS:
                wait_seconds = PASSWORD_RESET_OTP_RESEND_COOLDOWN_SECONDS - elapsed_seconds
                messages.info(
                    request,
                    f"An OTP was sent recently. Please wait {wait_seconds} second(s) before requesting another.",
                )
                return redirect('verify_password_otp')

        PasswordResetOTP.objects.filter(user=user, is_used=False).update(is_used=True)

        otp_code = _generate_password_reset_otp()
        PasswordResetOTP.objects.create(
            user=user,
            otp_hash=make_password(otp_code),
            expires_at=now + timedelta(minutes=PASSWORD_RESET_OTP_EXPIRY_MINUTES),
        )

        try:
            _send_password_reset_otp_email(user, otp_code, request)
        except Exception:
            messages.error(request, "Unable to send OTP email right now. Please try again shortly.")
            return render(request, 'users/forgot_password.html', {'form': form})

        messages.success(
            request,
            f"A 6-digit OTP has been sent to your registered email. It expires in {PASSWORD_RESET_OTP_EXPIRY_MINUTES} minutes.",
        )
        return redirect('verify_password_otp')

    return render(request, 'users/forgot_password.html', {'form': form})


def verify_password_otp(request):
    if request.user.is_authenticated:
        return redirect('dashboard')

    email = request.session.get(PASSWORD_RESET_EMAIL_SESSION_KEY)
    if not email:
        messages.info(request, "Enter your account email first to receive an OTP.")
        return redirect('forgot_password')

    form = OTPVerificationForm(request.POST or None)

    if request.method == 'POST' and form.is_valid():
        otp_code = form.cleaned_data['otp']
        user = User.objects.filter(email__iexact=email, is_active=True).first()

        if not user:
            messages.error(request, "Invalid or expired OTP. Please request a new one.")
            return redirect('forgot_password')

        otp_record = PasswordResetOTP.objects.filter(
            user=user,
            is_used=False,
            expires_at__gt=timezone.now(),
        ).order_by('-created_at').first()

        if not otp_record:
            messages.error(request, "Invalid or expired OTP. Please request a new one.")
            return redirect('forgot_password')

        if otp_record.attempts >= PASSWORD_RESET_OTP_MAX_ATTEMPTS:
            otp_record.is_used = True
            otp_record.save(update_fields=['is_used'])
            messages.error(request, "OTP attempt limit reached. Please request a new OTP.")
            return redirect('forgot_password')

        if not check_password(otp_code, otp_record.otp_hash):
            otp_record.attempts += 1
            update_fields = ['attempts']
            if otp_record.attempts >= PASSWORD_RESET_OTP_MAX_ATTEMPTS:
                otp_record.is_used = True
                update_fields.append('is_used')
            otp_record.save(update_fields=update_fields)

            if otp_record.is_used:
                messages.error(request, "OTP attempt limit reached. Please request a new OTP.")
                return redirect('forgot_password')

            remaining = PASSWORD_RESET_OTP_MAX_ATTEMPTS - otp_record.attempts
            messages.error(request, f"Incorrect OTP. {remaining} attempt(s) remaining.")
            return redirect('verify_password_otp')

        otp_record.is_used = True
        otp_record.save(update_fields=['is_used'])
        request.session[PASSWORD_RESET_VERIFIED_USER_SESSION_KEY] = user.id
        messages.success(request, "OTP verified. You can now set a new password.")
        return redirect('reset_password_otp')

    return render(
        request,
        'users/verify_password_otp.html',
        {
            'form': form,
            'masked_email': _mask_email(email),
            'otp_expiry_minutes': PASSWORD_RESET_OTP_EXPIRY_MINUTES,
        },
    )


def reset_password_otp(request):
    if request.user.is_authenticated:
        return redirect('dashboard')

    user_id = request.session.get(PASSWORD_RESET_VERIFIED_USER_SESSION_KEY)
    if not user_id:
        messages.info(request, "Verify your OTP before setting a new password.")
        return redirect('forgot_password')

    user = User.objects.filter(id=user_id, is_active=True).first()
    if not user:
        _clear_password_reset_session(request)
        messages.error(request, "Session expired. Please restart the password reset process.")
        return redirect('forgot_password')

    form = PasswordResetSetPasswordForm(user, request.POST or None)

    if request.method == 'POST' and form.is_valid():
        form.save()
        PasswordResetOTP.objects.filter(user=user, is_used=False).update(is_used=True)
        _clear_password_reset_session(request)
        messages.success(request, "Your password has been reset successfully. Please log in.")
        return redirect('login')

    return render(request, 'users/reset_password_otp.html', {'form': form})

@login_required
def dashboard(request):
    return render(request, 'dashboard.html')

@login_required
def profile(request):
    default_role = 'ADMIN' if request.user.is_superuser else 'STUDENT'
    profile_obj, created = Profile.objects.get_or_create(
        user=request.user,
        defaults={'role': default_role}
    )
    if request.user.is_superuser and (created or profile_obj.role != 'ADMIN'):
        profile_obj.role = 'ADMIN'
        profile_obj.save()
    return render(request, 'users/profile.html', {'profile_obj': profile_obj})


@login_required
def edit_profile(request):
    default_role = 'ADMIN' if request.user.is_superuser else 'STUDENT'
    profile_obj, created = Profile.objects.get_or_create(
        user=request.user,
        defaults={'role': default_role}
    )
    if request.user.is_superuser and (created or profile_obj.role != 'ADMIN'):
        profile_obj.role = 'ADMIN'
        profile_obj.save()

    if request.method == 'POST':
        form = ProfileUpdateForm(
            request.POST,
            user=request.user,
            profile=profile_obj,
            allow_role_edit=False
        )
        if form.is_valid():
            form.save()
            messages.success(request, "Your profile has been updated.")
            return redirect('profile')
    else:
        form = ProfileUpdateForm(
            user=request.user,
            profile=profile_obj,
            allow_role_edit=False
        )

    return render(request, 'users/edit_profile.html', {'form': form})


@login_required
def notification_preferences(request):
    preference_obj, _ = NotificationPreference.objects.get_or_create(user=request.user)
    if request.method == 'POST':
        form = NotificationPreferenceForm(request.POST, instance=preference_obj)
        if form.is_valid():
            form.save()
            log_audit(
                action='notification.preferences_updated',
                actor=request.user,
                details='Notification preferences updated',
                request=request,
            )
            messages.success(request, "Notification preferences updated.")
            return redirect('notification_preferences')
    else:
        form = NotificationPreferenceForm(instance=preference_obj)
    return render(request, 'users/notification_preferences.html', {'form': form})


@login_required
def api_token_management(request):
    token_obj = APIToken.objects.filter(user=request.user).first()

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'generate':
            if token_obj:
                new_token = token_obj.rotate()
            else:
                token_obj = APIToken.objects.create(user=request.user)
                new_token = token_obj.key
            request.session['latest_generated_api_token'] = new_token
            log_audit(
                action='api.token_rotated',
                actor=request.user,
                details='API token generated/rotated',
                request=request,
            )
            messages.success(request, "API token generated successfully.")
            return redirect('api_token_management')

    masked_token = ''
    if token_obj:
        masked_token = f"{token_obj.key[:8]}...{token_obj.key[-6:]}"
    latest_token = request.session.pop('latest_generated_api_token', '')

    return render(
        request,
        'users/api_token.html',
        {
            'token_obj': token_obj,
            'masked_token': masked_token,
            'latest_token': latest_token,
        },
    )


def api_docs(request):
    return render(request, 'api_docs.html')

@login_required
def login_redirect(request):
    if request.user.is_staff and request.user.is_superuser:
        return redirect('admin_home')
    else:
        return redirect('dashboard')


def _resolve_notification_destination(notification, user):
    event_type = (notification.event_type or 'GENERAL').upper()
    message = (notification.message or '').lower()

    if event_type in {'BOOKING_SUBMITTED', 'BOOKING_STATUS', 'WAITLIST'}:
        if 'waitlisted booking' in message or 'waitlisted' in message:
            return reverse('recurring_series'), 'Open Series'
        return reverse('booking_history'), 'Open Booking History'

    if event_type == 'SECURITY':
        return reverse('profile'), 'Open Profile'

    if event_type == 'ADMIN_ALERTS':
        if not (user.is_staff and user.is_superuser):
            return reverse('dashboard'), 'Open Dashboard'
        if 'registered' in message or 'awaiting approval' in message:
            return reverse('pending_requests'), 'Review User Requests'
        if 'booking' in message:
            return reverse('manage_requests'), 'Review Booking Requests'
        return reverse('admin_home'), 'Open Admin Dashboard'

    if user.is_staff and user.is_superuser:
        return reverse('admin_home'), 'Open Admin Dashboard'
    return reverse('dashboard'), 'Open Dashboard'

@login_required
def notifications(request):
    notifications_qs = Notification.objects.filter(user=request.user).order_by('-timestamp')
    unread_count_for_template = notifications_qs.filter(is_read=False).count()
    read_notifications_exist = notifications_qs.filter(is_read=True).exists()
    total_notifications = notifications_qs.count()
    notification_cards = []
    for notification in notifications_qs:
        destination_url, destination_label = _resolve_notification_destination(notification, request.user)
        notification_cards.append(
            {
                'notification': notification,
                'destination_url': destination_url,
                'destination_label': destination_label,
            }
        )

    return render(
        request,
        'notifications.html',
        {
            'notification_cards': notification_cards,
            'unread_count': unread_count_for_template,
            'read_notifications_exist': read_notifications_exist,
            'total_notifications': total_notifications,
        },
    )


@login_required
@require_POST
def mark_notification_read(request, notification_id):
    notification = get_object_or_404(Notification, id=notification_id, user=request.user)
    if not notification.is_read:
        notification.is_read = True
        notification.save(update_fields=['is_read'])

    unread_count = Notification.objects.filter(user=request.user, is_read=False).count()
    return JsonResponse({'success': True, 'unread_count': unread_count})

@login_required
@require_POST
def clear_notifications(request):
    Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
    messages.success(request, "All unread notifications marked as read.")
    return redirect('notifications')

@login_required
@require_POST
def delete_notifications(request):
    Notification.objects.filter(user=request.user, is_read=True).delete() # Delete only read notifications
    messages.success(request, "All viewed notifications have been deleted.")
    return redirect('notifications')

@login_required
def blocked_users(request):
    if not (request.user.is_staff and request.user.is_superuser):
        return redirect('dashboard')
    
    # Fetch inactive users (blocked). Note: This might include pending users depending on your logic.
    blocked_users = User.objects.filter(
        is_active=False,
        profile__is_banned=True,
        profile__is_deleted=False
    ).order_by('-date_joined')
    return render(request, 'blocked_users.html', {'blocked_users': blocked_users})

@login_required
@require_POST
def unban_user(request, user_id):
    if not (request.user.is_staff and request.user.is_superuser):
        return redirect('dashboard')
        
    user = get_object_or_404(User, id=user_id)
    user.is_active = True
    if hasattr(user, 'profile'):
        user.profile.is_banned = False
        user.profile.is_deleted = False
        user.profile.save()
    user.save()
    send_notification(
        user,
        event_key='security',
        message='Your account has been unbanned by an administrator.',
        email_subject='Account Unbanned',
    )
    log_audit(
        action='user.unbanned',
        actor=request.user,
        obj=user,
        request=request,
    )
    messages.success(request, f'User {user.username} has been unbanned.')
    return redirect('blocked_users')

@login_required
def deleted_users(request):
    if not (request.user.is_staff and request.user.is_superuser):
        return redirect('dashboard')
    
    deleted_users = User.objects.filter(profile__is_deleted=True).order_by('-date_joined')
    return render(request, 'deleted_users.html', {'deleted_users': deleted_users})

@login_required
@require_POST
def restore_user(request, user_id):
    if not (request.user.is_staff and request.user.is_superuser):
        return redirect('dashboard')
        
    user = get_object_or_404(User, id=user_id)
    user.is_active = True
    if hasattr(user, 'profile'):
        user.profile.is_deleted = False
        user.profile.is_banned = False
        user.profile.save()
    user.save()
    send_notification(
        user,
        event_key='security',
        message='Your account has been restored by an administrator.',
        email_subject='Account Restored',
    )
    log_audit(
        action='user.restored',
        actor=request.user,
        obj=user,
        request=request,
    )
    messages.success(request, f'User {user.username} has been restored.')
    return redirect('deleted_users')

@login_required
def cancelled_requests(request):
    if not (request.user.is_staff and request.user.is_superuser):
        return redirect('dashboard')
    
    # Fetch denied or cancelled bookings
    bookings = Booking.objects.filter(status__in=['DENIED', 'CANCELLED']).order_by('-start_time')
    return render(request, 'cancelled_requests.html', {'bookings': bookings})

@login_required
def delete_account(request):
    if request.method == 'POST':
        user = request.user
        username = user.username
        logout(request)
        log_audit(
            action='user.account_deleted',
            actor=user,
            details=f"username={username}",
            request=request,
        )
        user.delete()
        messages.success(request, "Your account has been successfully deleted.")
        return redirect('login')
    return redirect('profile')
