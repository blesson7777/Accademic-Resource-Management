import csv
from datetime import datetime, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import user_passes_test
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from booking.forms import BookingPolicyForm, ResourceBlackoutForm, ResourceForm
from booking.models import Booking, Resource, ResourceBlackout
from booking.services import (
    EARLY_CHECKIN_WINDOW_MINUTES,
    NO_SHOW_GRACE_MINUTES,
    SLOT_ENDING_SOON_MINUTES,
    apply_blackout_to_existing_bookings,
    can_check_in,
    can_check_out,
    get_booking_validation_token,
    get_booking_policy,
    has_blackout_overlap,
    mark_auto_checkouts,
    mark_checkin_reminder_alerts,
    mark_no_shows,
    mark_slot_ending_soon_alerts,
    promote_waitlisted_booking,
    send_booking_approval_notification,
)
from core.audit import log_audit
from core.forms import CancellationForm, DepartmentForm, ProfileUpdateForm
from core.models import AuditLog, Department, Profile
from core.notifications import send_notification


def is_admin(user):
    return user.is_staff and user.is_superuser


def _notify_waitlist_promotion(promoted_booking):
    if not promoted_booking:
        return
    send_booking_approval_notification(
        promoted_booking,
        event_key='waitlist',
        message=f"Your waitlisted booking for '{promoted_booking.resource.name}' has been auto-approved.",
        email_subject="Waitlisted Booking Promoted",
        email_body=f"Your waitlisted booking for '{promoted_booking.resource.name}' has been approved.",
        force_email=True,
    )


def _has_ongoing_approved_slot(resource, now=None):
    if not resource:
        return False
    now = now or timezone.now()
    return Booking.objects.filter(
        resource=resource,
        status='APPROVED',
        start_time__lte=now,
        end_time__gt=now,
    ).exists()


def _extract_recurrence_group_from_token(token):
    raw_token = (token or '').strip()
    if not raw_token:
        return ''
    token_lower = raw_token.lower()
    if token_lower.startswith('series:'):
        return raw_token.split(':', 1)[1].strip()
    return ''


def _select_series_booking_for_action(series_qs, action, now):
    checked_in_open = (
        series_qs.filter(checked_in_at__isnull=False, checked_out_at__isnull=True)
        .order_by('start_time')
        .first()
    )

    if action in {'auto', 'checkout'} and checked_in_open:
        return checked_in_open

    if action in {'auto', 'checkin'}:
        checkin_candidate = (
            series_qs.filter(
                status='APPROVED',
                checked_in_at__isnull=True,
                start_time__lte=now + timedelta(minutes=EARLY_CHECKIN_WINDOW_MINUTES),
                end_time__gte=now,
            )
            .order_by('start_time')
            .first()
        )
        if checkin_candidate:
            return checkin_candidate

    return (
        series_qs.filter(status='APPROVED').order_by('start_time').first()
        or series_qs.order_by('start_time').first()
    )


def _process_checkin_reminder_updates(actor=None, request=None):
    reminders = mark_checkin_reminder_alerts(window_minutes=EARLY_CHECKIN_WINDOW_MINUTES)

    for booking in reminders:
        now = timezone.now()
        remaining_minutes = max(int((booking.start_time - now).total_seconds() // 60), 0)
        start_label = timezone.localtime(booking.start_time).strftime('%b %d, %Y %H:%M')
        end_label = timezone.localtime(booking.end_time).strftime('%b %d, %Y %H:%M')

        send_notification(
            booking.user,
            event_key='booking_status',
            force_in_app=True,
            force_email=True,
            message=(
                f"Check-in reminder: Booking #{booking.id} for '{booking.resource.name}' "
                f"starts in {remaining_minutes} minute(s)."
            ),
            email_subject="Check-In Reminder: Slot Starts Soon",
            email_body=(
                "Your approved booking is about to start.\n\n"
                f"Booking ID: #{booking.id}\n"
                f"Resource: {booking.resource.name}\n"
                f"Slot: {start_label} to {end_label}\n"
                f"Time remaining: {remaining_minutes} minute(s)\n\n"
                "Please be ready to scan your QR token at check-in."
            ),
        )
        log_audit(
            action='booking.checkin_reminder_sent',
            actor=actor,
            obj=booking,
            details=f"window_minutes={EARLY_CHECKIN_WINDOW_MINUTES};remaining_minutes={remaining_minutes}",
            request=request,
        )

    return reminders


def _process_slot_ending_soon_updates(actor=None, request=None):
    alerts = mark_slot_ending_soon_alerts()

    for booking in alerts:
        now = timezone.now()
        remaining_minutes = max(int((booking.end_time - now).total_seconds() // 60), 0)
        start_label = timezone.localtime(booking.start_time).strftime('%b %d, %Y %H:%M')
        end_label = timezone.localtime(booking.end_time).strftime('%b %d, %Y %H:%M')

        send_notification(
            booking.user,
            event_key='booking_status',
            force_in_app=True,
            force_email=True,
            message=(
                f"Slot ending soon: Booking #{booking.id} for '{booking.resource.name}' "
                f"ends in {remaining_minutes} minute(s)."
            ),
            email_subject="Slot Ending Soon Reminder",
            email_body=(
                "Your active booking is nearing its end time.\n\n"
                f"Booking ID: #{booking.id}\n"
                f"Resource: {booking.resource.name}\n"
                f"Slot: {start_label} to {end_label}\n"
                f"Time remaining: {remaining_minutes} minute(s)\n\n"
                "Please complete check-out before the slot ends."
            ),
        )
        log_audit(
            action='booking.ending_soon_alert_sent',
            actor=actor,
            obj=booking,
            details=f"window_minutes={SLOT_ENDING_SOON_MINUTES};remaining_minutes={remaining_minutes}",
            request=request,
        )

    return alerts


def _process_no_show_updates(actor=None, request=None):
    no_shows = mark_no_shows()
    promoted_count = 0

    for booking in no_shows:
        start_label = timezone.localtime(booking.start_time).strftime('%b %d, %Y %H:%M')
        end_label = timezone.localtime(booking.end_time).strftime('%b %d, %Y %H:%M')
        send_notification(
            booking.user,
            event_key='booking_status',
            force_in_app=True,
            force_email=True,
            message=(
                f"No-show warning: Booking #{booking.id} for '{booking.resource.name}' "
                f"was marked NO_SHOW because check-in was not completed within "
                f"{NO_SHOW_GRACE_MINUTES} minutes."
            ),
            email_subject="No-Show Warning: Booking Marked",
            email_body=(
                "Your booking has been marked as NO_SHOW.\n\n"
                f"Booking ID: #{booking.id}\n"
                f"Resource: {booking.resource.name}\n"
                f"Slot: {start_label} to {end_label}\n"
                f"Reason: Check-in was not completed within {NO_SHOW_GRACE_MINUTES} minutes of slot start.\n\n"
                "Please use the QR check-in at the beginning of your next booking to avoid penalties."
            ),
        )
        log_audit(
            action='booking.no_show_marked',
            actor=actor,
            obj=booking,
            details=f"grace_minutes={NO_SHOW_GRACE_MINUTES}",
            request=request,
        )

        promoted = promote_waitlisted_booking(booking.resource)
        if promoted:
            promoted_count += 1
            _notify_waitlist_promotion(promoted)
            log_audit(
                action='booking.waitlist_promoted_after_no_show',
                actor=actor,
                obj=promoted,
                details=f"trigger_no_show_booking={booking.id}",
                request=request,
            )

    return no_shows, promoted_count


def _process_auto_checkout_updates(actor=None, request=None):
    auto_checked_out = mark_auto_checkouts()
    promoted_count = 0

    for booking in auto_checked_out:
        start_label = timezone.localtime(booking.start_time).strftime('%b %d, %Y %H:%M')
        end_label = timezone.localtime(booking.end_time).strftime('%b %d, %Y %H:%M')
        checked_out_label = timezone.localtime(booking.checked_out_at).strftime('%b %d, %Y %H:%M')
        send_notification(
            booking.user,
            event_key='booking_status',
            force_in_app=True,
            force_email=True,
            message=(
                f"Slot-over warning: Booking #{booking.id} for '{booking.resource.name}' "
                "has ended and was auto checked out."
            ),
            email_subject="Slot Over Warning: Auto Check-Out Applied",
            email_body=(
                "Your booking was automatically checked out because the slot end time was reached.\n\n"
                f"Booking ID: #{booking.id}\n"
                f"Resource: {booking.resource.name}\n"
                f"Slot: {start_label} to {end_label}\n"
                f"Auto check-out time: {checked_out_label}\n\n"
                "This slot is now closed."
            ),
        )
        log_audit(
            action='booking.auto_checked_out',
            actor=actor,
            obj=booking,
            details=f"ended_at={booking.end_time.isoformat()}",
            request=request,
        )

        promoted = promote_waitlisted_booking(booking.resource)
        if promoted:
            promoted_count += 1
            _notify_waitlist_promotion(promoted)
            log_audit(
                action='booking.waitlist_promoted_after_auto_checkout',
                actor=actor,
                obj=promoted,
                details=f"trigger_booking={booking.id}",
                request=request,
            )

    return auto_checked_out, promoted_count


def _process_time_based_updates(actor=None, request=None):
    checkin_reminders = _process_checkin_reminder_updates(actor=actor, request=request)
    ending_soon_alerts = _process_slot_ending_soon_updates(actor=actor, request=request)
    no_shows, no_show_promoted = _process_no_show_updates(actor=actor, request=request)
    auto_checked_out, auto_checkout_promoted = _process_auto_checkout_updates(actor=actor, request=request)
    return {
        'checkin_reminders': checkin_reminders,
        'ending_soon_alerts': ending_soon_alerts,
        'no_shows': no_shows,
        'auto_checked_out': auto_checked_out,
        'promoted_count': no_show_promoted + auto_checkout_promoted,
    }


def _cancel_user_active_bookings(target_user, *, actor=None, request=None, reason='account status change'):
    if not target_user:
        return {'cancelled_count': 0, 'promoted_count': 0}

    active_bookings = list(
        Booking.objects.select_related('resource', 'user')
        .filter(user=target_user, status__in=['APPROVED', 'PENDING', 'WAITLIST'])
        .order_by('start_time')
    )
    if not active_bookings:
        return {'cancelled_count': 0, 'promoted_count': 0}

    resources_with_freed_slots = set()
    for booking in active_bookings:
        previous_status = booking.status
        booking.status = 'CANCELLED'
        booking.paused_previous_status = ''
        booking.save(update_fields=['status', 'paused_previous_status'])
        if previous_status == 'APPROVED':
            resources_with_freed_slots.add(booking.resource)

        send_notification(
            booking.user,
            event_key='booking_status',
            force_in_app=True,
            force_email=True,
            message=(
                f"Booking #{booking.id} for '{booking.resource.name}' was cancelled automatically "
                f"due to {reason}."
            ),
            email_subject="Booking Cancelled Due to Account Status",
            email_body=(
                f"Booking ID: #{booking.id}\n"
                f"Resource: {booking.resource.name}\n"
                f"Slot: {timezone.localtime(booking.start_time).strftime('%b %d, %Y %H:%M')} "
                f"to {timezone.localtime(booking.end_time).strftime('%b %d, %Y %H:%M')}\n"
                f"Reason: {reason}\n\n"
                "If needed, contact an administrator for more details."
            ),
        )
        log_audit(
            action='booking.cancelled_due_user_status',
            actor=actor,
            obj=booking,
            details=f"previous_status={previous_status};reason={reason}",
            request=request,
        )

    promoted_count = 0
    for resource in resources_with_freed_slots:
        promoted = promote_waitlisted_booking(resource)
        if promoted:
            promoted_count += 1
            _notify_waitlist_promotion(promoted)
            log_audit(
                action='booking.waitlist_promoted_after_user_status_cancellation',
                actor=actor,
                obj=promoted,
                details=f"trigger_user={target_user.username};reason={reason}",
                request=request,
            )

    return {'cancelled_count': len(active_bookings), 'promoted_count': promoted_count}


@user_passes_test(is_admin)
def admin_home(request):
    return render(request, 'admin_home.html')


@user_passes_test(is_admin)
def ongoing_bookings(request):
    updates = _process_time_based_updates(actor=request.user, request=request)
    checkin_reminders = updates['checkin_reminders']
    no_shows = updates['no_shows']
    auto_checked_out = updates['auto_checked_out']
    promoted_count = updates['promoted_count']
    now = timezone.now()
    bookings = Booking.objects.filter(
        status='APPROVED',
        start_time__lte=now,
        end_time__gte=now,
    ).select_related('resource', 'user')

    if checkin_reminders:
        messages.info(
            request,
            f"Sent {len(checkin_reminders)} check-in reminder mail(s) for upcoming slots.",
        )
    if no_shows:
        messages.warning(
            request,
            (
                f"Auto-marked {len(no_shows)} booking(s) as NO_SHOW "
                f"(check-in not completed within {NO_SHOW_GRACE_MINUTES} minutes)."
            ),
        )
    if auto_checked_out:
        messages.warning(
            request,
            f"Slot-over warning issued: auto checked out {len(auto_checked_out)} booking(s) after end time.",
        )
    if promoted_count:
        messages.success(request, f"Auto-promoted {promoted_count} waitlisted booking(s) to APPROVED.")

    return render(request, 'ongoing_bookings.html', {'bookings': bookings})


@user_passes_test(is_admin)
def manage_users(request):
    has_cancelled = request.GET.get('has_cancelled') == '1'
    has_no_show = request.GET.get('has_no_show') == '1'

    pending_users = list(
        User.objects.filter(
            is_active=False,
            profile__is_banned=False,
            profile__is_deleted=False,
        )
    )
    active_users_qs = (
        User.objects.filter(is_active=True)
        .exclude(is_superuser=True)
        .exclude(profile__is_deleted=True)
        .annotate(
            cancelled_bookings_count=Count(
                'booking',
                filter=Q(booking__status='CANCELLED'),
                distinct=True,
            ),
            no_show_bookings_count=Count(
                'booking',
                filter=Q(booking__status='NO_SHOW'),
                distinct=True,
            ),
        )
    )

    if has_cancelled:
        active_users_qs = active_users_qs.filter(cancelled_bookings_count__gt=0)
    if has_no_show:
        active_users_qs = active_users_qs.filter(no_show_bookings_count__gt=0)

    active_users = list(active_users_qs)

    for managed_user in pending_users + active_users:
        Profile.objects.get_or_create(user=managed_user, defaults={'role': 'STUDENT'})

    return render(
        request,
        'manage_users.html',
        {
            'pending_users': pending_users,
            'active_users': active_users,
            'filter_has_cancelled': has_cancelled,
            'filter_has_no_show': has_no_show,
        },
    )


@user_passes_test(is_admin)
def edit_user(request, user_id):
    user = get_object_or_404(User, id=user_id)
    if user.is_superuser:
        messages.error(request, "Superuser accounts are not editable from this page.")
        return redirect('manage_users')

    profile_obj, _ = Profile.objects.get_or_create(user=user, defaults={'role': 'STUDENT'})
    if request.method == 'POST':
        form = ProfileUpdateForm(
            request.POST,
            user=user,
            profile=profile_obj,
            allow_role_edit=True,
        )
        if form.is_valid():
            form.save()
            log_audit(
                action='user.updated_by_admin',
                actor=request.user,
                obj=user,
                details=f"target={user.username}",
                request=request,
            )
            messages.success(request, f"User {user.username} updated.")
            return redirect('manage_users')
    else:
        form = ProfileUpdateForm(
            user=user,
            profile=profile_obj,
            allow_role_edit=True,
        )

    return render(request, 'admin_edit_user.html', {'target_user': user, 'form': form})


@user_passes_test(is_admin)
def pending_requests(request):
    pending_users = list(
        User.objects.filter(
            is_active=False,
            profile__is_banned=False,
            profile__is_deleted=False,
        )
    )
    for pending_user in pending_users:
        Profile.objects.get_or_create(user=pending_user, defaults={'role': 'STUDENT'})
    return render(request, 'pending_requests.html', {'pending_users': pending_users})


@user_passes_test(is_admin)
def manage_departments(request):
    departments = Department.objects.prefetch_related('semesters').order_by('name')
    return render(request, 'manage_departments.html', {'departments': departments})


@user_passes_test(is_admin)
def add_department(request):
    if request.method == 'POST':
        form = DepartmentForm(request.POST)
        if form.is_valid():
            department = form.save()
            log_audit(
                action='department.created',
                actor=request.user,
                obj=department,
                request=request,
            )
            messages.success(request, f"Department {department.code} created.")
            return redirect('manage_departments')
    else:
        form = DepartmentForm()
    return render(request, 'department_form.html', {'form': form, 'is_edit': False})


@user_passes_test(is_admin)
def edit_department(request, department_id):
    department = get_object_or_404(Department, id=department_id)
    if request.method == 'POST':
        form = DepartmentForm(request.POST, instance=department)
        if form.is_valid():
            department = form.save()
            log_audit(
                action='department.updated',
                actor=request.user,
                obj=department,
                request=request,
            )
            messages.success(
                request,
                f"Department {department.code} updated. Semester hierarchy synchronized to {department.total_semesters}.",
            )
            return redirect('manage_departments')
    else:
        form = DepartmentForm(instance=department)
    return render(request, 'department_form.html', {'form': form, 'is_edit': True, 'department': department})


@user_passes_test(is_admin)
@require_POST
def toggle_department_status(request, department_id):
    department = get_object_or_404(Department, id=department_id)
    department.is_active = not department.is_active
    department.save()
    status_label = "activated" if department.is_active else "deactivated"
    log_audit(
        action='department.status_toggled',
        actor=request.user,
        obj=department,
        details=f"is_active={department.is_active}",
        request=request,
    )
    messages.info(request, f"Department {department.code} {status_label}.")
    return redirect('manage_departments')


@user_passes_test(is_admin)
def manage_resources(request):
    resources = Resource.objects.annotate(
        active_blackouts=Count('blackouts', filter=Q(blackouts__is_active=True), distinct=True)
    ).order_by('name')
    return render(request, 'manage_resources.html', {'resources': resources})


@user_passes_test(is_admin)
def add_resource(request):
    if request.method == 'POST':
        form = ResourceForm(request.POST, request.FILES)
        if form.is_valid():
            resource = form.save()
            log_audit(
                action='resource.created',
                actor=request.user,
                obj=resource,
                request=request,
            )
            messages.success(request, f"Resource '{resource.name}' created.")
            return redirect('manage_resources')
    else:
        form = ResourceForm()
    return render(request, 'add_resource.html', {'form': form})


@user_passes_test(is_admin)
def edit_resource(request, resource_id):
    resource = get_object_or_404(Resource, pk=resource_id)
    if request.method == 'POST':
        form = ResourceForm(request.POST, request.FILES, instance=resource)
        if form.is_valid():
            resource = form.save()
            log_audit(
                action='resource.updated',
                actor=request.user,
                obj=resource,
                request=request,
            )
            messages.success(request, f"Resource '{resource.name}' updated.")
            return redirect('manage_resources')
    else:
        form = ResourceForm(instance=resource)
    return render(request, 'edit_resource.html', {'form': form, 'resource': resource})


@user_passes_test(is_admin)
def delete_resource(request, resource_id):
    resource = get_object_or_404(Resource, pk=resource_id)
    if request.method == 'POST':
        resource.is_active = False
        resource.save(update_fields=['is_active'])
        log_audit(
            action='resource.archived',
            actor=request.user,
            obj=resource,
            request=request,
        )
        messages.warning(request, f"Resource '{resource.name}' archived.")
        return redirect('manage_resources')
    return render(request, 'delete_resource.html', {'resource': resource})


@user_passes_test(is_admin)
def manage_blackouts(request):
    selected_resource_id = request.GET.get('resource_id')
    initial = {}
    if selected_resource_id and selected_resource_id.isdigit():
        initial['resource'] = int(selected_resource_id)

    if request.method == 'POST':
        form = ResourceBlackoutForm(request.POST)
        if form.is_valid():
            blackout_resource = form.cleaned_data.get('resource')
            if _has_ongoing_approved_slot(blackout_resource):
                form.add_error(
                    None,
                    (
                        "Cannot schedule maintenance while an active ongoing approved slot exists "
                        f"for '{blackout_resource.name}'."
                    ),
                )
            else:
                blackout = form.save(commit=False)
                blackout.created_by = request.user
                blackout.save()
                impact_summary = apply_blackout_to_existing_bookings(blackout)
                log_audit(
                    action='resource.blackout_created',
                    actor=request.user,
                    obj=blackout,
                    details=(
                        f"resource={blackout.resource_id};"
                        f"impacted={impact_summary['impacted_count']};"
                        f"moved_to_waitlist={impact_summary['moved_to_waitlist_count']};"
                        f"waitlist_suggestions={impact_summary['waitlist_suggestion_count']};"
                        f"cancelled={impact_summary['cancelled_count']}"
                    ),
                    request=request,
                )
                messages.success(
                    request,
                    (
                        "Blackout window created. "
                        f"Impacted: {impact_summary['impacted_count']}, "
                        f"Moved to waitlist: {impact_summary['moved_to_waitlist_count']}, "
                        f"Waitlist suggestions: {impact_summary['waitlist_suggestion_count']}, "
                        f"Cancelled: {impact_summary['cancelled_count']}."
                    ),
                )
                return redirect('manage_blackouts')
    else:
        form = ResourceBlackoutForm(initial=initial)

    blackouts = ResourceBlackout.objects.select_related('resource', 'created_by').order_by('-start_time')
    if selected_resource_id and selected_resource_id.isdigit():
        blackouts = blackouts.filter(resource_id=int(selected_resource_id))

    context = {
        'form': form,
        'blackouts': blackouts,
        'resources': Resource.objects.filter(is_active=True).order_by('name'),
        'selected_resource_id': selected_resource_id or '',
    }
    return render(request, 'manage_blackouts.html', context)


@user_passes_test(is_admin)
@require_POST
def toggle_blackout_status(request, blackout_id):
    blackout = get_object_or_404(ResourceBlackout, id=blackout_id)
    if not blackout.is_active and _has_ongoing_approved_slot(blackout.resource):
        messages.error(
            request,
            (
                "Cannot activate maintenance while an active ongoing approved slot exists "
                f"for '{blackout.resource.name}'."
            ),
        )
        return redirect('manage_blackouts')

    blackout.is_active = not blackout.is_active
    blackout.save(update_fields=['is_active'])
    impact_summary = None
    if blackout.is_active:
        impact_summary = apply_blackout_to_existing_bookings(blackout)
    log_audit(
        action='resource.blackout_toggled',
        actor=request.user,
        obj=blackout,
        details=(
            f"is_active={blackout.is_active}"
            + (
                f";impacted={impact_summary['impacted_count']};"
                f"moved_to_waitlist={impact_summary['moved_to_waitlist_count']};"
                f"waitlist_suggestions={impact_summary['waitlist_suggestion_count']};"
                f"cancelled={impact_summary['cancelled_count']}"
                if impact_summary
                else ''
            )
        ),
        request=request,
    )
    if impact_summary:
        messages.info(
            request,
            (
                "Blackout activated and impacts applied. "
                f"Impacted: {impact_summary['impacted_count']}, "
                f"Moved to waitlist: {impact_summary['moved_to_waitlist_count']}, "
                f"Waitlist suggestions: {impact_summary['waitlist_suggestion_count']}, "
                f"Cancelled: {impact_summary['cancelled_count']}."
            ),
        )
    else:
        messages.info(request, "Blackout status updated.")
    return redirect('manage_blackouts')


@user_passes_test(is_admin)
@require_POST
def delete_blackout(request, blackout_id):
    blackout = get_object_or_404(ResourceBlackout, id=blackout_id)
    resource_name = blackout.resource.name
    log_audit(
        action='resource.blackout_deleted',
        actor=request.user,
        obj=blackout,
        request=request,
    )
    blackout.delete()
    messages.warning(request, f"Blackout removed for {resource_name}.")
    return redirect('manage_blackouts')


@user_passes_test(is_admin)
def manage_requests(request):
    updates = _process_time_based_updates(actor=request.user, request=request)
    checkin_reminders = updates['checkin_reminders']
    no_shows = updates['no_shows']
    auto_checked_out = updates['auto_checked_out']
    promoted_count = updates['promoted_count']
    bookings = list(
        Booking.objects.select_related('user', 'resource')
        .exclude(status__in=['DENIED', 'CANCELLED', 'COMPLETED'])
        .annotate(
            status_priority=Case(
                When(status='PENDING', then=Value(0)),
                When(status='WAITLIST', then=Value(1)),
                When(status='APPROVED', then=Value(2)),
                When(status='NO_SHOW', then=Value(3)),
                default=Value(9),
                output_field=IntegerField(),
            )
        )
        .order_by('status_priority', '-priority_score', 'start_time', 'id')
    )
    series_groups = {}
    for booking in bookings:
        recurrence_group = (booking.recurrence_group or '').strip()
        if recurrence_group:
            series_groups.setdefault(recurrence_group, []).append(booking)

    request_rows = []
    seen_groups = set()
    status_order = ['PENDING', 'WAITLIST', 'APPROVED', 'NO_SHOW']
    terminal_statuses = {'DENIED', 'CANCELLED', 'COMPLETED', 'NO_SHOW'}
    for booking in bookings:
        recurrence_group = (booking.recurrence_group or '').strip()
        if not recurrence_group:
            request_rows.append(
                {
                    'is_series': False,
                    'booking': booking,
                    'status': booking.status,
                    'can_decide': booking.status in {'PENDING', 'WAITLIST'},
                    'is_approved': booking.status == 'APPROVED',
                }
            )
            continue

        if recurrence_group in seen_groups:
            continue
        seen_groups.add(recurrence_group)

        grouped = series_groups.get(recurrence_group, [])
        grouped = sorted(grouped, key=lambda item: (item.start_time, item.id))
        status_counts = {}
        checked_in_count = 0
        manageable_occurrence_count = 0
        for occurrence in grouped:
            status_counts[occurrence.status] = status_counts.get(occurrence.status, 0) + 1
            if occurrence.checked_in_at and not occurrence.checked_out_at:
                checked_in_count += 1
            if occurrence.status not in terminal_statuses:
                manageable_occurrence_count += 1

        request_rows.append(
            {
                'is_series': True,
                'booking': booking,
                'status': booking.status,
                'group': recurrence_group,
                'occurrence_count': len(grouped),
                'series_start': min(item.start_time for item in grouped),
                'series_end': max(item.end_time for item in grouped),
                'checked_in_count': checked_in_count,
                'status_summary': ", ".join(
                    f"{status}: {status_counts[status]}"
                    for status in status_order
                    if status_counts.get(status)
                ),
                'occurrences': grouped,
                'manageable_occurrence_count': manageable_occurrence_count,
                'can_decide': any(item.status in {'PENDING', 'WAITLIST'} for item in grouped),
                'is_approved': any(item.status == 'APPROVED' for item in grouped),
                'can_cancel_series': any(item.status not in terminal_statuses for item in grouped),
            }
        )

    cancellation_form = CancellationForm()
    if checkin_reminders:
        messages.info(
            request,
            f"Sent {len(checkin_reminders)} check-in reminder mail(s) for upcoming slots.",
        )
    if no_shows:
        messages.warning(
            request,
            (
                f"Auto-marked {len(no_shows)} booking(s) as NO_SHOW "
                f"(check-in not completed within {NO_SHOW_GRACE_MINUTES} minutes)."
            ),
        )
    if auto_checked_out:
        messages.warning(
            request,
            f"Slot-over warning issued: auto checked out {len(auto_checked_out)} booking(s) after end time.",
        )
    if promoted_count:
        messages.success(request, f"Auto-promoted {promoted_count} waitlisted booking(s) to APPROVED.")
    return render(
        request,
        'manage_requests.html',
        {
            'bookings': bookings,
            'request_rows': request_rows,
            'cancellation_form': cancellation_form,
        },
    )


@user_passes_test(is_admin)
@require_POST
def update_booking_status(request, booking_id, action):
    if action not in {'approve', 'deny'}:
        messages.error(request, "Invalid booking action.")
        return redirect('manage_requests')

    policy = get_booking_policy()
    scope = (request.POST.get('scope') or '').strip().lower()

    with transaction.atomic():
        booking = get_object_or_404(Booking.objects.select_for_update(), id=booking_id)
        recurrence_group = (booking.recurrence_group or '').strip()
        if scope == 'series' and recurrence_group:
            target_bookings = list(
                Booking.objects.select_for_update()
                .filter(
                    recurrence_group=recurrence_group,
                    user=booking.user,
                    resource=booking.resource,
                )
                .exclude(status__in=['DENIED', 'CANCELLED', 'COMPLETED'])
                .order_by('start_time', 'id')
            )
        else:
            target_bookings = [booking]

        approved_count = 0
        denied_count = 0
        blocked_count = 0
        displaced_count = 0
        approved_targets = []
        denied_targets = []
        is_series_action = len(target_bookings) > 1

        for target in target_bookings:
            if action == 'approve':
                if target.status not in {'PENDING', 'WAITLIST'}:
                    continue
                if has_blackout_overlap(target.resource, target.start_time, target.end_time):
                    blocked_count += 1
                    continue

                overlapping_approved = Booking.objects.select_for_update().filter(
                    resource=target.resource,
                    status='APPROVED',
                    start_time__lt=target.end_time,
                    end_time__gt=target.start_time,
                ).exclude(id=target.id)

                if overlapping_approved.exists():
                    preemptable = (
                        policy.enable_priority_preemption
                        and all(conflict.priority_score < target.priority_score for conflict in overlapping_approved)
                    )
                    if preemptable:
                        for displaced in overlapping_approved:
                            displaced_count += 1
                            displaced.status = 'WAITLIST'
                            displaced.save(update_fields=['status'])
                            send_notification(
                                displaced.user,
                                event_key='booking_status',
                                message=(
                                    f"Your booking #{displaced.id} was moved to waitlist due to a higher-priority request."
                                ),
                                email_subject="Booking Moved to Waitlist",
                                email_body=(
                                    f"Your booking for '{displaced.resource.name}' was moved to waitlist "
                                    f"after a higher-priority request."
                                ),
                            )
                            log_audit(
                                action='booking.moved_to_waitlist_by_priority',
                                actor=request.user,
                                obj=displaced,
                                details=f"replaced_by={target.id};priority={target.priority_score}",
                                request=request,
                            )
                    else:
                        blocked_count += 1
                        continue

                target.status = 'APPROVED'
                target.checkin_reminder_sent_at = None
                target.save(update_fields=['status', 'checkin_reminder_sent_at'])
                if is_series_action:
                    approved_targets.append(target)
                else:
                    send_booking_approval_notification(target, force_email=True)
                log_audit(
                    action='booking.approved',
                    actor=request.user,
                    obj=target,
                    details=f"priority={target.priority_score};displaced={displaced_count}",
                    request=request,
                )
                approved_count += 1
            else:
                if target.status in {'DENIED', 'CANCELLED', 'COMPLETED'}:
                    continue
                target.status = 'DENIED'
                target.save(update_fields=['status'])
                if is_series_action:
                    denied_targets.append(target)
                else:
                    send_notification(
                        target.user,
                        event_key='booking_status',
                        message=f"Your booking for '{target.resource.name}' has been denied.",
                        email_subject="Booking Denied",
                        email_body=f"Your booking for '{target.resource.name}' has been denied.",
                    )
                log_audit(
                    action='booking.denied',
                    actor=request.user,
                    obj=target,
                    request=request,
                )
                denied_count += 1

        if action == 'approve' and is_series_action and approved_targets:
            representative = approved_targets[0]
            token_value = get_booking_validation_token(representative)
            send_booking_approval_notification(
                representative,
                message=(
                    f"Recurring series {recurrence_group} approval update: "
                    f"{approved_count} occurrence(s) approved."
                ),
                email_subject="Recurring Booking Series Approved",
                email_body=(
                    f"Your recurring series {recurrence_group} for '{representative.resource.name}' was reviewed.\n"
                    f"Approved occurrences: {approved_count}\n"
                    f"Blocked occurrences: {blocked_count}\n"
                    f"Series token: {token_value}\n\n"
                    "Only one confirmation email is sent for this recurring approval action."
                ),
                force_email=True,
            )
        if action == 'deny' and is_series_action and denied_targets:
            representative = denied_targets[0]
            send_notification(
                representative.user,
                event_key='booking_status',
                message=(
                    f"Recurring series {recurrence_group} update: "
                    f"{denied_count} occurrence(s) denied."
                ),
                email_subject="Recurring Booking Series Denied",
                email_body=(
                    f"Your recurring series {recurrence_group} for '{representative.resource.name}' "
                    f"has {denied_count} denied occurrence(s)."
                ),
                force_email=True,
            )

        if action == 'approve':
            if approved_count:
                if is_series_action:
                    messages.success(
                        request,
                        f"Series approved: {approved_count} occurrence(s) approved.",
                    )
                else:
                    messages.success(request, f"Booking #{booking.id} approved.")
            if blocked_count:
                if is_series_action:
                    messages.warning(
                        request,
                        f"{blocked_count} occurrence(s) could not be approved due to overlap/blackout constraints.",
                    )
                else:
                    messages.error(
                        request,
                        (
                            f"Cannot approve '{booking.resource.name}' for this slot because it overlaps "
                            "an approved booking with equal/higher priority or a blackout window."
                        ),
                    )
            if displaced_count:
                messages.info(
                    request,
                    f"{displaced_count} previously approved booking(s) were moved to WAITLIST by priority override.",
                )
            if not approved_count and not blocked_count:
                messages.info(request, "No eligible occurrence was pending approval.")
        else:
            if denied_count:
                if is_series_action:
                    messages.warning(request, f"Series denied: {denied_count} occurrence(s) denied.")
                else:
                    messages.warning(request, f"Booking #{booking.id} denied.")
            else:
                messages.info(request, "No eligible occurrence was available to deny.")

    return redirect('manage_requests')


@user_passes_test(is_admin)
@require_POST
def approve_user(request, user_id):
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
        message="Your account has been approved by an administrator.",
        email_subject="Account Approved",
    )
    log_audit(
        action='user.approved',
        actor=request.user,
        obj=user,
        request=request,
    )
    messages.success(request, f"User {user.username} approved.")
    return redirect('manage_users')


@user_passes_test(is_admin)
@require_POST
def reject_user(request, user_id):
    user = get_object_or_404(User, id=user_id)
    profile, _ = Profile.objects.get_or_create(user=user, defaults={'role': 'STUDENT'})
    user.is_active = False
    user.save(update_fields=['is_active'])
    profile.is_deleted = True
    profile.is_banned = False
    profile.save()
    booking_updates = _cancel_user_active_bookings(
        user,
        actor=request.user,
        request=request,
        reason='account deletion by administrator',
    )
    log_audit(
        action='user.rejected',
        actor=request.user,
        obj=user,
        request=request,
    )
    messages.warning(request, f"User {user.username} moved to deleted users.")
    if booking_updates['cancelled_count']:
        messages.info(
            request,
            (
                f"Auto-cancelled {booking_updates['cancelled_count']} active booking(s) "
                f"for {user.username}."
            ),
        )
    if booking_updates['promoted_count']:
        messages.success(
            request,
            f"Auto-promoted {booking_updates['promoted_count']} waitlisted booking(s) after cancellation.",
        )
    return redirect('manage_users')


@user_passes_test(is_admin)
@require_POST
def ban_user(request, user_id):
    user = get_object_or_404(User, id=user_id)
    user.is_active = False
    if hasattr(user, 'profile'):
        user.profile.is_banned = True
        user.profile.is_deleted = False
        user.profile.save()
    user.save()
    booking_updates = _cancel_user_active_bookings(
        user,
        actor=request.user,
        request=request,
        reason='account ban by administrator',
    )
    send_notification(
        user,
        event_key='security',
        message="Your account has been banned. Contact the administrator for details.",
        email_subject="Account Banned",
    )
    log_audit(
        action='user.banned',
        actor=request.user,
        obj=user,
        request=request,
    )
    messages.warning(request, f"User {user.username} has been banned.")
    if booking_updates['cancelled_count']:
        messages.info(
            request,
            (
                f"Auto-cancelled {booking_updates['cancelled_count']} active booking(s) "
                f"for {user.username}."
            ),
        )
    if booking_updates['promoted_count']:
        messages.success(
            request,
            f"Auto-promoted {booking_updates['promoted_count']} waitlisted booking(s) after cancellation.",
        )
    return redirect('manage_users')


@user_passes_test(is_admin)
@require_POST
def cancel_booking(request, booking_id):
    booking = get_object_or_404(Booking, id=booking_id)
    form = CancellationForm(request.POST)
    if form.is_valid():
        reason = form.cleaned_data['reason']
        booking.status = 'CANCELLED'
        booking.save(update_fields=['status'])

        send_notification(
            booking.user,
            event_key='booking_status',
            message=(
                f"Your booking for '{booking.resource.name}' has been cancelled by an administrator. "
                f"Reason: {reason}"
            ),
            email_subject="Booking Cancelled",
            email_body=f"Your booking for '{booking.resource.name}' has been cancelled. Reason: {reason}",
        )
        promoted = promote_waitlisted_booking(booking.resource)
        _notify_waitlist_promotion(promoted)
        log_audit(
            action='booking.cancelled_by_admin',
            actor=request.user,
            obj=booking,
            details=f"reason={reason}",
            request=request,
        )
        if promoted:
            messages.info(request, f"Waitlisted booking #{promoted.id} auto-approved.")
        messages.warning(request, f"Booking #{booking.id} cancelled.")
    else:
        messages.error(request, "Cancellation reason is required.")

    return redirect('manage_requests')


@user_passes_test(is_admin)
@require_POST
def cancel_recurring_series_admin(request, group_id):
    form = CancellationForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Cancellation reason is required.")
        return redirect('manage_requests')

    reason = form.cleaned_data['reason']
    with transaction.atomic():
        series_bookings = list(
            Booking.objects.select_for_update()
            .select_related('resource', 'user')
            .filter(recurrence_group=group_id)
            .exclude(status__in=['DENIED', 'CANCELLED', 'COMPLETED', 'NO_SHOW'])
            .order_by('start_time', 'id')
        )

        if not series_bookings:
            messages.info(request, f"No active occurrence found for recurring series {group_id}.")
            return redirect('manage_requests')

        user = series_bookings[0].user
        resource = series_bookings[0].resource
        cancelled_count = 0
        promoted_count = 0
        approved_cancelled_by_resource = {}

        for booking in series_bookings:
            previous_status = booking.status
            booking.status = 'CANCELLED'
            booking.paused_previous_status = ''
            booking.save(update_fields=['status', 'paused_previous_status'])
            cancelled_count += 1

            if previous_status == 'APPROVED':
                approved_cancelled_by_resource[booking.resource_id] = (
                    approved_cancelled_by_resource.get(booking.resource_id, 0) + 1
                )

            log_audit(
                action='booking.series_cancelled_by_admin',
                actor=request.user,
                obj=booking,
                details=f"group={group_id};reason={reason};previous_status={previous_status}",
                request=request,
            )

        for resource_id, slot_count in approved_cancelled_by_resource.items():
            target_resource = Resource.objects.filter(id=resource_id).first()
            if not target_resource:
                continue
            for _ in range(slot_count):
                promoted = promote_waitlisted_booking(target_resource)
                if not promoted:
                    break
                promoted_count += 1
                _notify_waitlist_promotion(promoted)

        send_notification(
            user,
            event_key='booking_status',
            message=(
                f"Recurring series {group_id} for '{resource.name}' was cancelled by an administrator. "
                f"Occurrences cancelled: {cancelled_count}. Reason: {reason}"
            ),
            email_subject="Recurring Series Cancelled",
            email_body=(
                f"Your recurring booking series {group_id} for '{resource.name}' was cancelled.\n"
                f"Occurrences cancelled: {cancelled_count}\n"
                f"Reason: {reason}\n\n"
                "If required, please submit a new request."
            ),
            force_email=True,
        )

    messages.warning(
        request,
        f"Cancelled {cancelled_count} occurrence(s) from recurring series {group_id}.",
    )
    if promoted_count:
        messages.success(
            request,
            f"Auto-promoted {promoted_count} waitlisted booking(s) after recurring-series cancellation.",
        )
    return redirect('manage_requests')


@user_passes_test(is_admin)
def all_approved_bookings(request):
    bookings = Booking.objects.filter(status='APPROVED').order_by('-start_time')
    return render(request, 'all_approved_bookings.html', {'bookings': bookings})


@user_passes_test(is_admin)
def booking_policy(request):
    policy = get_booking_policy()
    if request.method == 'POST':
        form = BookingPolicyForm(request.POST, instance=policy)
        if form.is_valid():
            form.save()
            log_audit(
                action='booking.policy_updated',
                actor=request.user,
                obj=policy,
                request=request,
            )
            messages.success(request, "Booking policy updated.")
            return redirect('booking_policy')
    else:
        form = BookingPolicyForm(instance=policy)
    return render(request, 'booking_policy.html', {'form': form, 'policy': policy})


@user_passes_test(is_admin)
def checkin_scanner(request):
    updates = _process_time_based_updates(actor=request.user, request=request)
    checkin_reminders = updates['checkin_reminders']
    no_shows = updates['no_shows']
    auto_checked_out = updates['auto_checked_out']
    promoted_count = updates['promoted_count']
    recent, next_resource_slots, _ = _build_checkin_scanner_snapshot()

    if checkin_reminders:
        messages.info(
            request,
            f"Sent {len(checkin_reminders)} check-in reminder mail(s) for upcoming slots.",
        )
    if no_shows:
        messages.warning(
            request,
            (
                f"Auto-marked {len(no_shows)} booking(s) as NO_SHOW "
                f"(check-in not completed within {NO_SHOW_GRACE_MINUTES} minutes)."
            ),
        )
    if auto_checked_out:
        messages.warning(
            request,
            f"Slot-over warning issued: auto checked out {len(auto_checked_out)} booking(s) after end time.",
        )
    if promoted_count:
        messages.success(request, f"Auto-promoted {promoted_count} waitlisted booking(s) to APPROVED.")

    return render(
        request,
        'checkin_scanner.html',
        {
            'recent_bookings': recent,
            'next_resource_slots': next_resource_slots,
            'next_slot_count': len(next_resource_slots),
            'timezone_name': timezone.get_current_timezone_name(),
            'refreshed_at': timezone.localtime(timezone.now()).strftime('%H:%M:%S'),
        },
    )


def _duration_label(total_seconds):
    safe_seconds = max(int(total_seconds), 0)
    hours, remainder = divmod(safe_seconds, 3600)
    minutes, _ = divmod(remainder, 60)

    if hours and minutes:
        return f"{hours}h {minutes}m"
    if hours:
        return f"{hours}h"
    return f"{minutes}m"


def _slot_priority_tuple(slot):
    return (
        slot.get('priority_rank', 9),
        slot.get('remaining_seconds', 10**9),
        slot['booking'].start_time,
        slot['resource'].name.lower(),
        slot['booking'].id,
    )


def _build_checkin_scanner_snapshot():
    now = timezone.now()
    active_slot_statuses = {'APPROVED'}

    recent = (
        Booking.objects.select_related('resource', 'user')
        .exclude(status__in=['CANCELLED', 'WAITLIST', 'NO_SHOW', 'PENDING'])
        .filter(start_time__gte=now - timedelta(days=2))
        .annotate(
            completion_rank=Case(
                When(status='COMPLETED', then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
        .order_by('completion_rank', 'start_time')[:10]
    )

    upcoming = (
        Booking.objects.select_related('resource', 'user')
        .filter(
            resource__is_active=True,
            status__in=active_slot_statuses,
            end_time__gte=now,
        )
        .order_by('start_time', 'resource__name')
    )
    next_resource_slots_by_resource = {}
    for booking in upcoming:
        is_ongoing = booking.start_time <= now <= booking.end_time
        slot_kind = 'upcoming'
        priority_rank = 2
        remaining_seconds = max((booking.start_time - now).total_seconds(), 0)

        if is_ongoing:
            if booking.status == 'APPROVED' and not booking.checked_in_at:
                no_show_at = booking.start_time + timedelta(minutes=NO_SHOW_GRACE_MINUTES)
                remaining_to_no_show = max((no_show_at - now).total_seconds(), 0)
                slot_kind = 'checkin_pending'
                priority_rank = 0
                remaining_seconds = remaining_to_no_show
                timing_label = f"Check-in pending - NO_SHOW in {_duration_label(remaining_to_no_show)}"
            else:
                remaining_to_checkout = max((booking.end_time - now).total_seconds(), 0)
                slot_kind = 'checked_in'
                priority_rank = 1
                remaining_seconds = remaining_to_checkout
                timing_label = f"Checkout in {_duration_label(remaining_to_checkout)}"
        else:
            timing_label = f"Starts in {_duration_label(remaining_seconds)}"

        slot_payload = {
            'resource': booking.resource,
            'booking': booking,
            'is_ongoing': is_ongoing,
            'timing_label': timing_label,
            'slot_kind': slot_kind,
            'priority_rank': priority_rank,
            'remaining_seconds': int(remaining_seconds),
        }
        existing = next_resource_slots_by_resource.get(booking.resource_id)
        if not existing or _slot_priority_tuple(slot_payload) < _slot_priority_tuple(existing):
            next_resource_slots_by_resource[booking.resource_id] = slot_payload

    next_resource_slots = sorted(next_resource_slots_by_resource.values(), key=_slot_priority_tuple)
    return recent, next_resource_slots, now


@user_passes_test(is_admin)
def checkin_scanner_data(request):
    updates = _process_time_based_updates(actor=request.user, request=request)
    recent, next_resource_slots, now = _build_checkin_scanner_snapshot()

    recent_data = []
    for booking in recent:
        recent_data.append(
            {
                'id': booking.id,
                'user_name': booking.user.username,
                'resource_name': booking.resource.name,
                'status': booking.status,
                'start_label': timezone.localtime(booking.start_time).strftime('%b %d %H:%M'),
                'checkin_label': (
                    timezone.localtime(booking.checked_in_at).strftime('%b %d %H:%M')
                    if booking.checked_in_at
                    else '-'
                ),
            }
        )

    next_slots_data = []
    for slot in next_resource_slots:
        slot_kind = slot.get('slot_kind')
        if slot_kind == 'checkin_pending':
            status = 'CHECK-IN PENDING'
            status_class = 'bg-warning text-dark'
        elif slot_kind == 'checked_in':
            status = 'CHECKED IN'
            status_class = 'bg-info text-dark'
        else:
            status = slot['booking'].status
            if status == 'APPROVED':
                status_class = 'bg-success'
            elif status == 'WAITLIST':
                status_class = 'bg-warning text-dark'
            else:
                status_class = 'bg-secondary'
        next_slots_data.append(
            {
                'resource_name': slot['resource'].name,
                'status': status,
                'status_class': status_class,
                'start_label': timezone.localtime(slot['booking'].start_time).strftime('%b %d, %H:%M'),
                'end_label': timezone.localtime(slot['booking'].end_time).strftime('%H:%M'),
                'user_name': slot['booking'].user.username,
                'timing_label': slot['timing_label'],
                'is_ongoing': slot['is_ongoing'],
                'slot_kind': slot_kind,
                'remaining_seconds': slot.get('remaining_seconds', 0),
            }
        )

    return JsonResponse(
        {
            'ok': True,
            'refreshed_at': timezone.localtime(now).strftime('%H:%M:%S'),
            'next_slot_count': len(next_slots_data),
            'next_resource_slots': next_slots_data,
            'recent_bookings': recent_data,
            'update_counts': {
                'checkin_reminders': len(updates['checkin_reminders']),
                'ending_soon': len(updates['ending_soon_alerts']),
                'no_shows': len(updates['no_shows']),
                'auto_checked_out': len(updates['auto_checked_out']),
                'promoted': updates['promoted_count'],
            },
        }
    )


@user_passes_test(is_admin)
@require_POST
def process_checkin_action(request):
    token = (request.POST.get('token') or '').strip()
    action = (request.POST.get('action') or 'auto').strip().lower()
    confirm_checkout = (request.POST.get('confirm_checkout') or '').strip().lower() in {
        '1',
        'true',
        'yes',
        'on',
    }

    if action not in {'auto', 'checkin', 'checkout'}:
        return JsonResponse({'ok': False, 'message': 'Invalid action.'}, status=400)

    with transaction.atomic():
        now = timezone.now()
        base_qs = Booking.objects.select_for_update().select_related('resource', 'user')
        booking = base_qs.filter(check_in_token=token).first()
        if not booking:
            recurrence_group = _extract_recurrence_group_from_token(token)
            if recurrence_group:
                series_qs = base_qs.filter(recurrence_group=recurrence_group)
                booking = _select_series_booking_for_action(series_qs, action, now)
        if not booking:
            return JsonResponse({'ok': False, 'message': 'Invalid QR/token.'}, status=400)

        if action == 'auto':
            if booking.checked_in_at and not booking.checked_out_at:
                action = 'checkout'
            else:
                action = 'checkin'

        if action == 'checkin':
            if not can_check_in(booking):
                if booking.status != 'APPROVED':
                    message = f"Booking #{booking.id} is not approved for check-in."
                elif booking.checked_in_at:
                    message = f"Booking #{booking.id} is already checked in."
                else:
                    policy = get_booking_policy()
                    checkin_open = booking.start_time - timedelta(minutes=policy.checkin_grace_minutes)
                    if now < checkin_open:
                        wait_seconds = (checkin_open - now).total_seconds()
                        checkin_open_label = timezone.localtime(checkin_open).strftime('%b %d, %Y %H:%M')
                        message = (
                            f"Check-in opens in {_duration_label(wait_seconds)} "
                            f"at {checkin_open_label}."
                        )
                    elif now > booking.end_time:
                        ended_label = timezone.localtime(booking.end_time).strftime('%b %d, %Y %H:%M')
                        message = f"This slot ended at {ended_label}. Check-in is closed."
                    else:
                        message = 'Check-in is not allowed for this booking at this time.'
                return JsonResponse(
                    {'ok': False, 'message': message},
                    status=400,
                )

            booking.checked_in_at = now
            booking.checked_out_at = None
            booking.checked_in_by = request.user
            booking.no_show_marked = False
            booking.ending_soon_alert_sent_at = None
            booking.save(
                update_fields=[
                    'checked_in_at',
                    'checked_out_at',
                    'checked_in_by',
                    'no_show_marked',
                    'ending_soon_alert_sent_at',
                ]
            )
            send_notification(
                booking.user,
                event_key='booking_status',
                message=f"You have been checked in for '{booking.resource.name}'.",
                email_subject="Checked In",
            )
            log_audit(
                action='booking.checked_in',
                actor=request.user,
                obj=booking,
                request=request,
            )
            return JsonResponse(
                {
                    'ok': True,
                    'action': 'checkin',
                    'booking_id': booking.id,
                    'message': f"Checked in booking #{booking.id}.",
                    'time_remaining_seconds': max(int((booking.end_time - now).total_seconds()), 0),
                    'time_remaining_message': (
                        f"Time remaining in this slot: "
                        f"{_duration_label((booking.end_time - now).total_seconds())} "
                        f"(until {timezone.localtime(booking.end_time).strftime('%H:%M')})."
                    ),
                }
            )

        if not can_check_out(booking):
            if booking.checked_out_at:
                message = f"Booking #{booking.id} is already checked out."
            elif not booking.checked_in_at:
                message = "This booking has not been checked in yet."
            else:
                message = 'Check-out is not allowed for this booking.'
            return JsonResponse({'ok': False, 'message': message}, status=400)

        if now < booking.end_time and not confirm_checkout:
            end_time_local = timezone.localtime(booking.end_time).strftime('%b %d, %Y %H:%M')
            return JsonResponse(
                {
                    'ok': False,
                    'requires_confirmation': True,
                    'confirmation_action': 'checkout',
                    'booking_id': booking.id,
                    'message': (
                        f"Booking #{booking.id} ends at {end_time_local}. "
                        "Confirm early check-out to release this slot now."
                    ),
                }
            )

        booking.checked_out_at = now
        booking.status = 'COMPLETED'
        booking.save(update_fields=['checked_out_at', 'status'])
        send_notification(
            booking.user,
            event_key='booking_status',
            message=f"You have been checked out for '{booking.resource.name}'. Booking marked completed.",
            email_subject="Checked Out",
        )
        promoted = promote_waitlisted_booking(booking.resource)
        _notify_waitlist_promotion(promoted)

        details = 'early_checkout=true' if now < booking.end_time else ''
        log_audit(
            action='booking.checked_out',
            actor=request.user,
            obj=booking,
            details=details,
            request=request,
        )

        response_message = f"Checked out booking #{booking.id}."
        if promoted:
            response_message += f" Waitlisted booking #{promoted.id} promoted to approved."

        return JsonResponse(
            {
                'ok': True,
                'action': 'checkout',
                'booking_id': booking.id,
                'promoted_booking_id': promoted.id if promoted else None,
                'message': response_message,
            }
        )


@user_passes_test(is_admin)
@require_POST
def mark_no_shows_view(request):
    updates = _process_time_based_updates(actor=request.user, request=request)
    checkin_reminders = updates['checkin_reminders']
    no_shows = updates['no_shows']
    auto_checked_out = updates['auto_checked_out']
    promoted_count = updates['promoted_count']
    if checkin_reminders:
        messages.info(
            request,
            f"Sent {len(checkin_reminders)} check-in reminder mail(s) for upcoming slots.",
        )
    if no_shows:
        messages.warning(
            request,
            (
                f"Marked {len(no_shows)} booking(s) as NO_SHOW "
                f"using the {NO_SHOW_GRACE_MINUTES}-minute check-in rule."
            ),
        )
    if auto_checked_out:
        messages.warning(
            request,
            f"Slot-over warning issued: auto checked out {len(auto_checked_out)} booking(s) after end time.",
        )
    if not no_shows and not auto_checked_out:
        messages.info(request, "No no-show or overdue checked-in bookings were found.")
    if promoted_count:
        messages.success(request, f"Auto-promoted {promoted_count} waitlisted booking(s) to APPROVED.")
    return redirect('manage_requests')


@user_passes_test(is_admin)
def reports_dashboard(request):
    now = timezone.now()
    lookback = now - timedelta(days=30)
    bookings_30d = Booking.objects.filter(created_at__gte=lookback)
    policy = get_booking_policy()

    context = {
        'total_resources': Resource.objects.count(),
        'active_resources': Resource.objects.filter(is_active=True).count(),
        'total_bookings_30d': bookings_30d.count(),
        'approved_30d': bookings_30d.filter(status='APPROVED').count(),
        'pending_30d': bookings_30d.filter(status='PENDING').count(),
        'waitlist_30d': bookings_30d.filter(status='WAITLIST').count(),
        'cancelled_30d': bookings_30d.filter(status='CANCELLED').count(),
        'no_show_30d': bookings_30d.filter(status='NO_SHOW').count(),
        'top_resources': bookings_30d.values('resource__name').annotate(total=Count('id')).order_by('-total')[:5],
        'daily_forecast': _build_simple_forecast(),
        'policy': policy,
    }
    return render(request, 'reports_dashboard.html', context)


def _build_simple_forecast():
    now = timezone.now()
    historical = Booking.objects.filter(
        start_time__gte=now - timedelta(days=56),
        status__in=['APPROVED', 'COMPLETED', 'PENDING', 'WAITLIST', 'NO_SHOW'],
    )

    by_weekday = {}
    for booking in historical:
        weekday = booking.start_time.weekday()
        by_weekday[weekday] = by_weekday.get(weekday, 0) + 1

    forecast = []
    for offset in range(1, 8):
        day = now + timedelta(days=offset)
        forecast.append(
            {
                'date': day.date(),
                'predicted_requests': by_weekday.get(day.weekday(), 0),
            }
        )
    return forecast


@user_passes_test(is_admin)
def export_all_bookings_csv(request):
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="all_bookings.csv"'
    writer = csv.writer(response)
    writer.writerow(
        ['ID', 'User', 'Resource', 'Purpose', 'Status', 'Priority', 'Checked In', 'Checked Out', 'Start', 'End', 'Created']
    )

    for booking in Booking.objects.select_related('user', 'resource').order_by('-created_at'):
        writer.writerow(
            [
                booking.id,
                booking.user.username,
                booking.resource.name,
                booking.get_purpose_display(),
                booking.status,
                booking.priority_score,
                booking.checked_in_at.isoformat() if booking.checked_in_at else '',
                booking.checked_out_at.isoformat() if booking.checked_out_at else '',
                booking.start_time.isoformat(),
                booking.end_time.isoformat(),
                booking.created_at.isoformat(),
            ]
        )
    return response


@user_passes_test(is_admin)
def simulate_conflicts(request):
    resource_id = request.GET.get('resource_id')
    start = request.GET.get('start')
    end = request.GET.get('end')

    if not (resource_id and start and end):
        return JsonResponse({'error': 'resource_id, start, and end are required'}, status=400)

    try:
        start_dt = datetime.fromisoformat(start)
        end_dt = datetime.fromisoformat(end)
        if timezone.is_naive(start_dt):
            start_dt = timezone.make_aware(start_dt, timezone.get_current_timezone())
        if timezone.is_naive(end_dt):
            end_dt = timezone.make_aware(end_dt, timezone.get_current_timezone())
    except ValueError:
        return JsonResponse({'error': 'Invalid datetime format. Use ISO format.'}, status=400)

    conflicts = Booking.objects.filter(
        resource_id=resource_id,
        status='APPROVED',
        start_time__lt=end_dt,
        end_time__gt=start_dt,
    ).select_related('user', 'resource')

    data = [
        {
            'booking_id': booking.id,
            'resource': booking.resource.name,
            'user': booking.user.username,
            'start': booking.start_time.isoformat(),
            'end': booking.end_time.isoformat(),
            'priority': booking.priority_score,
        }
        for booking in conflicts
    ]
    return JsonResponse({'count': len(data), 'conflicts': data})


@user_passes_test(is_admin)
def audit_logs(request):
    search = (request.GET.get('q') or '').strip()
    action_filter = (request.GET.get('action') or '').strip()

    logs = AuditLog.objects.select_related('actor').all()
    if search:
        logs = logs.filter(
            Q(action__icontains=search)
            | Q(actor__username__icontains=search)
            | Q(object_type__icontains=search)
            | Q(object_id__icontains=search)
            | Q(details__icontains=search)
        )
    if action_filter:
        logs = logs.filter(action__icontains=action_filter)

    logs = logs[:500]
    return render(
        request,
        'audit_logs.html',
        {
            'logs': logs,
            'search': search,
            'action_filter': action_filter,
        },
    )
