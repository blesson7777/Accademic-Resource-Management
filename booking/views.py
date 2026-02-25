import csv
import uuid
from datetime import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.views.decorators.http import require_POST

from booking.forms import BookingEditForm, BookingForm
from booking.models import Booking, Resource, ResourceBlackout
from booking.services import (
    build_occurrences,
    calculate_priority_score,
    get_booking_validation_token,
    get_resource_daily_availability,
    has_approved_overlap,
    has_blackout_overlap,
    is_low_risk_auto_approval,
    promote_waitlisted_booking,
    quota_validation_error,
    reset_maintenance_reschedule_fields,
    send_booking_approval_notification,
    suggest_next_available_slot,
)
from core.api_auth import api_auth_required
from core.audit import log_audit
from core.notifications import send_notification


def _parse_filter_window(date_value, start_time_value, end_time_value):
    if not (date_value and start_time_value and end_time_value):
        return None
    try:
        date_obj = datetime.strptime(date_value, '%Y-%m-%d').date()
        start_obj = datetime.strptime(start_time_value, '%H:%M').time()
        end_obj = datetime.strptime(end_time_value, '%H:%M').time()
        start_dt = timezone.make_aware(datetime.combine(date_obj, start_obj))
        end_dt = timezone.make_aware(datetime.combine(date_obj, end_obj))
        if end_dt <= start_dt:
            return None
        return start_dt, end_dt
    except ValueError:
        return None


def _parse_iso_date(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except ValueError:
        return None


def _parse_iso_datetime(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if timezone.is_naive(parsed):
        return timezone.make_aware(parsed, timezone.get_current_timezone())
    return parsed


def _safe_next_redirect(request, fallback_url):
    next_url = (request.POST.get('next') or '').strip()
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(next_url)
    return redirect(fallback_url)


def _serialize_period(start_time, end_time):
    start_local = timezone.localtime(start_time)
    end_local = timezone.localtime(end_time)
    return {
        'start': start_local.strftime('%H:%M'),
        'end': end_local.strftime('%H:%M'),
        'label': f"{start_local.strftime('%H:%M')} - {end_local.strftime('%H:%M')}",
        'start_value': start_local.strftime('%Y-%m-%d %H:%M'),
        'end_value': end_local.strftime('%Y-%m-%d %H:%M'),
    }


def _serialize_booking_slot(booking, include_user=False):
    payload = {
        'id': booking.id,
        'status': booking.status,
        'start': timezone.localtime(booking.start_time).strftime('%H:%M'),
        'end': timezone.localtime(booking.end_time).strftime('%H:%M'),
        'label': (
            f"{timezone.localtime(booking.start_time).strftime('%H:%M')} - "
            f"{timezone.localtime(booking.end_time).strftime('%H:%M')} ({booking.status})"
        ),
    }
    if include_user:
        payload['user'] = booking.user.username
    return payload


def _serialize_blackout_slot(blackout, *, day_start=None, day_end=None):
    start_value = blackout.start_time
    end_value = blackout.end_time
    if day_start and day_end:
        start_value = max(start_value, day_start)
        end_value = min(end_value, day_end)

    start_local = timezone.localtime(start_value)
    end_local = timezone.localtime(end_value)
    reason = (blackout.reason or '').strip()
    label = f"{start_local.strftime('%H:%M')} - {end_local.strftime('%H:%M')} (Maintenance)"
    if reason:
        label = f"{label} - {reason}"
    return {
        'id': blackout.id,
        'start': start_local.strftime('%H:%M'),
        'end': end_local.strftime('%H:%M'),
        'label': label,
        'reason': reason,
    }


def _mark_waitlist_promotion_notification(promoted_booking):
    if not promoted_booking:
        return
    send_booking_approval_notification(
        promoted_booking,
        message=f"Your waitlisted booking for '{promoted_booking.resource.name}' has been auto-approved.",
        event_key='waitlist',
        email_subject="Waitlisted Booking Promoted",
        email_body=f"Your waitlisted booking for '{promoted_booking.resource.name}' has been approved.",
        force_email=True,
    )


def resource_list(request):
    all_active_resources = Resource.objects.filter(is_active=True)
    resources = all_active_resources

    query = (request.GET.get('q') or '').strip()
    resource_type = (request.GET.get('resource_type') or '').strip()
    min_capacity = (request.GET.get('min_capacity') or '').strip()
    has_av = request.GET.get('has_av') == '1'
    available_only = request.GET.get('available_only') == '1'
    date_value = (request.GET.get('date') or '').strip()
    start_time_value = (request.GET.get('start_time') or '').strip()
    end_time_value = (request.GET.get('end_time') or '').strip()

    if query:
        resources = resources.filter(
            Q(name__icontains=query)
            | Q(location__icontains=query)
            | Q(description__icontains=query)
            | Q(resource_type__icontains=query)
        )

    valid_types = {choice[0] for choice in Resource.RESOURCE_TYPES}
    if resource_type in valid_types:
        resources = resources.filter(resource_type=resource_type)

    if min_capacity.isdigit():
        resources = resources.filter(capacity__gte=int(min_capacity))

    if has_av:
        resources = resources.filter(has_av_equipment=True)

    selected_window = _parse_filter_window(date_value, start_time_value, end_time_value)
    if available_only and selected_window:
        start_dt, end_dt = selected_window
        conflicting_resource_ids = set(
            Booking.objects.filter(
                status='APPROVED',
                start_time__lt=end_dt,
                end_time__gt=start_dt,
            ).values_list('resource_id', flat=True)
        )
        blackout_resource_ids = set(
            Resource.objects.filter(
                blackouts__is_active=True,
                blackouts__start_time__lt=end_dt,
                blackouts__end_time__gt=start_dt,
            ).values_list('id', flat=True)
        )
        resources = resources.exclude(id__in=(conflicting_resource_ids | blackout_resource_ids))
    elif available_only and not selected_window:
        messages.info(request, "Set date, start time, and end time to filter by availability.")

    active_filter_count = sum(
        [
            bool(query),
            bool(resource_type),
            bool(min_capacity),
            bool(has_av),
            bool(available_only),
            bool(date_value),
            bool(start_time_value),
            bool(end_time_value),
        ]
    )
    filtered_count = resources.count()
    total_count = all_active_resources.count()
    type_distribution = []
    type_label_map = dict(Resource.RESOURCE_TYPES)
    for item in resources.values('resource_type').annotate(total=Count('id')).order_by('-total'):
        type_code = item['resource_type']
        type_distribution.append(
            {
                'code': type_code,
                'label': type_label_map.get(type_code, type_code),
                'total': item['total'],
            }
        )

    context = {
        'resources': resources,
        'resources_count': filtered_count,
        'resources_total_count': total_count,
        'active_filter_count': active_filter_count,
        'type_distribution': type_distribution,
        'filter_query': query,
        'filter_resource_type': resource_type,
        'filter_min_capacity': min_capacity,
        'filter_has_av': has_av,
        'filter_available_only': available_only,
        'filter_date': date_value,
        'filter_start_time': start_time_value,
        'filter_end_time': end_time_value,
        'resource_types': Resource.RESOURCE_TYPES,
    }
    return render(request, 'booking/resource_list.html', context)


@login_required
def book_resource(request, resource_id):
    if request.user.is_staff or request.user.is_superuser:
        messages.warning(request, "Administrators cannot submit booking requests through this form.")
        return redirect('resource_list')

    resource = get_object_or_404(Resource, id=resource_id)

    if request.method == 'POST':
        form = BookingForm(request.POST, resource=resource, user=request.user)
        if form.is_valid():
            cleaned = form.cleaned_data
            base_start = cleaned['start_time']
            base_end = cleaned['end_time']
            purpose_display = dict(Booking.PURPOSE_CHOICES).get(cleaned['purpose'], cleaned['purpose'])
            occurrences = build_occurrences(
                base_start,
                base_end,
                cleaned.get('is_recurring', False),
                cleaned.get('recurrence_pattern') or 'NONE',
                cleaned.get('recurrence_count') or 1,
            )
            recurrence_group = uuid.uuid4().hex[:12] if len(occurrences) > 1 else ''

            created = []
            try:
                with transaction.atomic():
                    for index, (start_time, end_time) in enumerate(occurrences, start=1):
                        if has_blackout_overlap(resource, start_time, end_time):
                            raise ValueError(
                                f"Occurrence {index}: selected slot overlaps a blackout/maintenance window."
                            )

                        quota_error = quota_validation_error(request.user, cleaned['department'], start_time)
                        if quota_error:
                            raise ValueError(f"Occurrence {index}: {quota_error}")

                        has_overlap = has_approved_overlap(resource, start_time, end_time)
                        if has_overlap and cleaned.get('join_waitlist_if_conflict'):
                            status = 'WAITLIST'
                        elif has_overlap:
                            status = 'PENDING'
                        elif is_low_risk_auto_approval(cleaned, start_time, end_time):
                            status = 'APPROVED'
                        else:
                            status = 'PENDING'

                        title_suffix = f" [R{index}/{len(occurrences)}]" if len(occurrences) > 1 else ""
                        booking = Booking.objects.create(
                            user=request.user,
                            resource=resource,
                            first_name=cleaned['first_name'],
                            last_name=cleaned['last_name'],
                            department=cleaned['department'],
                            semester=cleaned.get('semester', ''),
                            id_number=cleaned['id_number'],
                            purpose=cleaned['purpose'],
                            purpose_description=cleaned.get('purpose_description', ''),
                            title=f"{purpose_display} - {cleaned['last_name']}{title_suffix}",
                            start_time=start_time,
                            end_time=end_time,
                            status=status,
                            recurrence_group=recurrence_group or None,
                            recurrence_pattern=cleaned.get('recurrence_pattern') or 'NONE',
                            recurrence_index=index,
                            recurrence_count=len(occurrences),
                            priority_score=calculate_priority_score(request.user, cleaned['purpose']),
                        )
                        created.append(booking)
            except ValueError as exc:
                form.add_error(None, str(exc))
            else:
                waitlisted_count = sum(1 for booking in created if booking.status == 'WAITLIST')
                approved_count = sum(1 for booking in created if booking.status == 'APPROVED')
                pending_count = sum(1 for booking in created if booking.status == 'PENDING')
                approved_bookings = [booking for booking in created if booking.status == 'APPROVED']
                is_recurring_series = len(created) > 1
                submission_message = (
                    f"Submitted {len(created)} booking request(s) for '{resource.name}'. "
                    f"Approved: {approved_count}, Pending: {pending_count}, Waitlisted: {waitlisted_count}."
                )
                submission_email_body = (
                    f"You submitted {len(created)} booking request(s) for {resource.name}. "
                    f"Approved: {approved_count}, Pending: {pending_count}, Waitlisted: {waitlisted_count}."
                )

                if is_recurring_series:
                    if approved_bookings:
                        representative_booking = approved_bookings[0]
                        validation_token = get_booking_validation_token(representative_booking)
                        send_notification(
                            request.user,
                            event_key='general',
                            message=submission_message,
                            email_subject="Recurring Booking Submitted",
                            email_body=submission_email_body,
                            force_in_app=True,
                            force_email=False,
                        )
                        send_booking_approval_notification(
                            representative_booking,
                            message=(
                                f"Recurring booking series submitted for '{resource.name}'. "
                                f"Approved: {approved_count}, Pending: {pending_count}, Waitlisted: {waitlisted_count}."
                            ),
                            email_subject="Recurring Booking Confirmation",
                            email_body=(
                                f"Your recurring booking series for '{resource.name}' was submitted.\n"
                                f"Approved: {approved_count}, Pending: {pending_count}, Waitlisted: {waitlisted_count}.\n"
                                f"Series token: {validation_token}\n\n"
                                "One QR slip is attached for the recurring series."
                            ),
                            force_email=True,
                        )
                    else:
                        send_notification(
                            request.user,
                            event_key='booking_submitted',
                            message=submission_message,
                            email_subject="Recurring Booking Submitted",
                            email_body=submission_email_body,
                            force_in_app=True,
                            force_email=True,
                        )
                else:
                    send_notification(
                        request.user,
                        event_key='booking_submitted',
                        message=submission_message,
                        email_subject="Academic Resource Booking Submitted",
                        email_body=submission_email_body,
                    )
                    for approved_booking in approved_bookings:
                        send_booking_approval_notification(
                            approved_booking,
                            message=f"Your booking for '{resource.name}' has been approved.",
                            email_subject="Booking Approved",
                            email_body=f"Your booking for '{resource.name}' has been approved. Your QR slip is attached.",
                            force_email=True,
                        )

                admins = User.objects.filter(is_staff=True, is_superuser=True, is_active=True)
                for admin_user in admins:
                    send_notification(
                        admin_user,
                        event_key='admin_alerts',
                        message=(
                            f"New booking request(s) for '{resource.name}' by "
                            f"{request.user.username} ({len(created)} item(s))."
                        ),
                    )

                log_audit(
                    action='booking.submitted',
                    actor=request.user,
                    obj=created[0] if created else None,
                    details=(
                        f"resource={resource.id};count={len(created)};"
                        f"approved={approved_count};pending={pending_count};waitlist={waitlisted_count}"
                    ),
                    request=request,
                )

                messages.success(
                    request,
                    f"Submitted {len(created)} request(s). Approved: {approved_count}, Pending: {pending_count}, Waitlisted: {waitlisted_count}.",
                )
                return redirect('resource_list')
    else:
        form = BookingForm(resource=resource, user=request.user)

    return render(request, 'booking/booking_form.html', {'form': form, 'resource': resource})


@login_required
def resource_availability(request, resource_id):
    resource = get_object_or_404(Resource, id=resource_id, is_active=True)

    requested_date = _parse_iso_date((request.GET.get('date') or '').strip())
    if not requested_date:
        requested_date = timezone.localdate()

    exclude_booking_id = request.GET.get('exclude_booking_id')
    try:
        exclude_booking_id = int(exclude_booking_id) if exclude_booking_id else None
    except (TypeError, ValueError):
        exclude_booking_id = None

    availability = get_resource_daily_availability(
        resource,
        requested_date,
        exclude_booking_id=exclude_booking_id,
    )

    approved_slots_qs = Booking.objects.filter(
        resource=resource,
        status='APPROVED',
        start_time__lt=availability['window_end'],
        end_time__gt=availability['effective_start'],
    ).order_by('start_time')
    if exclude_booking_id:
        approved_slots_qs = approved_slots_qs.exclude(id=exclude_booking_id)

    waitlist_slots_qs = Booking.objects.filter(
        resource=resource,
        status='WAITLIST',
        start_time__date=requested_date,
    ).order_by('start_time')
    if exclude_booking_id:
        waitlist_slots_qs = waitlist_slots_qs.exclude(id=exclude_booking_id)

    free_periods = [_serialize_period(start_time, end_time) for start_time, end_time in availability['free_periods']]
    approved_slots = [_serialize_booking_slot(booking) for booking in approved_slots_qs]
    waitlist_slots = [_serialize_booking_slot(booking) for booking in waitlist_slots_qs]

    payload = {
        'ok': True,
        'date': requested_date.isoformat(),
        'resource': {
            'id': resource.id,
            'name': resource.name,
        },
        'availability_window': {
            'start': timezone.localtime(availability['effective_start']).strftime('%H:%M')
            if availability['effective_start']
            else '',
            'end': timezone.localtime(availability['window_end']).strftime('%H:%M')
            if availability['window_end']
            else '',
        },
        'free_periods': free_periods,
        'approved_slots': approved_slots,
        'waitlist_slots': waitlist_slots,
        'message': (
            "No free period found for this date."
            if not free_periods
            else f"{len(free_periods)} free period(s) found."
        ),
    }
    return JsonResponse(payload)


@login_required
def calendar_day_details(request):
    requested_date = _parse_iso_date((request.GET.get('date') or '').strip())
    if not requested_date:
        return JsonResponse({'ok': False, 'error': 'Invalid date.'}, status=400)

    resources = list(Resource.objects.filter(is_active=True).order_by('name'))
    day_start = timezone.make_aware(datetime.combine(requested_date, datetime.min.time()))
    day_end = day_start + timezone.timedelta(days=1)
    bookings_qs = (
        Booking.objects.select_related('resource', 'user')
        .filter(resource__in=resources, start_time__date=requested_date)
        .exclude(status__in=['DENIED', 'CANCELLED', 'NO_SHOW'])
        .order_by('resource__name', 'start_time')
    )
    blackouts_qs = (
        ResourceBlackout.objects.select_related('resource')
        .filter(
            resource__in=resources,
            is_active=True,
            start_time__lt=day_end,
            end_time__gt=day_start,
        )
        .order_by('resource__name', 'start_time')
    )

    include_user = bool(request.user.is_staff and request.user.is_superuser)
    grouped = {}
    for booking in bookings_qs:
        entry = grouped.setdefault(
            booking.resource_id,
            {'booked_slots': [], 'waitlist_slots': [], 'maintenance_slots': []},
        )
        slot_payload = _serialize_booking_slot(booking, include_user=include_user)
        if booking.status == 'WAITLIST':
            entry['waitlist_slots'].append(slot_payload)
        else:
            entry['booked_slots'].append(slot_payload)
    for blackout in blackouts_qs:
        entry = grouped.setdefault(
            blackout.resource_id,
            {'booked_slots': [], 'waitlist_slots': [], 'maintenance_slots': []},
        )
        entry['maintenance_slots'].append(
            _serialize_blackout_slot(blackout, day_start=day_start, day_end=day_end)
        )

    resources_payload = []
    for resource in resources:
        availability = get_resource_daily_availability(resource, requested_date)
        resource_slots = grouped.get(
            resource.id,
            {'booked_slots': [], 'waitlist_slots': [], 'maintenance_slots': []},
        )
        resources_payload.append(
            {
                'id': resource.id,
                'name': resource.name,
                'resource_type': resource.get_resource_type_display(),
                'location': resource.location,
                'free_periods': [
                    _serialize_period(start_time, end_time)
                    for start_time, end_time in availability['free_periods']
                ],
                'booked_slots': resource_slots['booked_slots'],
                'waitlist_slots': resource_slots['waitlist_slots'],
                'maintenance_slots': resource_slots['maintenance_slots'],
            }
        )

    return JsonResponse(
        {
            'ok': True,
            'date': requested_date.isoformat(),
            'resources': resources_payload,
            'summary': {
                'resource_count': len(resources_payload),
                'booked_count': sum(len(item['booked_slots']) for item in resources_payload),
                'waitlist_count': sum(len(item['waitlist_slots']) for item in resources_payload),
                'free_period_count': sum(len(item['free_periods']) for item in resources_payload),
                'maintenance_count': sum(len(item['maintenance_slots']) for item in resources_payload),
            },
        }
    )


@login_required
def booking_history(request):
    bookings = list(
        Booking.objects.filter(user=request.user)
        .select_related('resource')
        .order_by('-created_at')
    )

    series_map = {}
    history_cards = []
    status_priority = ['APPROVED', 'WAITLIST', 'PENDING', 'COMPLETED', 'CANCELLED', 'NO_SHOW', 'DENIED']
    terminal_statuses = {'DENIED', 'CANCELLED', 'COMPLETED', 'NO_SHOW'}
    now = timezone.now()

    for booking in bookings:
        recurrence_group = (booking.recurrence_group or '').strip()
        if not recurrence_group:
            history_cards.append(
                {
                    'kind': 'single',
                    'booking': booking,
                    'sort_time': booking.created_at,
                }
            )
            continue

        group_entry = series_map.setdefault(
            recurrence_group,
            {
                'kind': 'series',
                'group': recurrence_group,
                'booking': booking,
                'preferred_booking': booking if booking.status == 'APPROVED' else None,
                'occurrence_count': 0,
                'series_start': booking.start_time,
                'series_end': booking.end_time,
                'latest_created_at': booking.created_at,
                'status_counts': {},
                'pattern_display': booking.get_recurrence_pattern_display(),
                'occurrences': [],
            },
        )

        group_entry['occurrence_count'] += 1
        group_entry['series_start'] = min(group_entry['series_start'], booking.start_time)
        group_entry['series_end'] = max(group_entry['series_end'], booking.end_time)
        group_entry['status_counts'][booking.status] = group_entry['status_counts'].get(booking.status, 0) + 1
        group_entry['occurrences'].append(booking)

        if booking.status == 'APPROVED':
            preferred = group_entry.get('preferred_booking')
            if not preferred or booking.created_at > preferred.created_at:
                group_entry['preferred_booking'] = booking

        if booking.created_at > group_entry['latest_created_at']:
            group_entry['latest_created_at'] = booking.created_at
            group_entry['booking'] = booking
            group_entry['pattern_display'] = booking.get_recurrence_pattern_display()

    for group_entry in series_map.values():
        group_entry['booking'] = group_entry.get('preferred_booking') or group_entry['booking']
        group_entry.pop('preferred_booking', None)
        display_status = 'PENDING'
        for status in status_priority:
            if group_entry['status_counts'].get(status):
                display_status = status
                break
        group_entry['display_status'] = display_status
        group_entry['status_summary'] = ", ".join(
            f"{status}: {group_entry['status_counts'][status]}"
            for status in status_priority
            if group_entry['status_counts'].get(status)
        )
        group_entry['occurrences'].sort(key=lambda item: (item.start_time, item.id))
        group_entry['cancelable_occurrences'] = [
            occurrence
            for occurrence in group_entry['occurrences']
            if occurrence.status not in terminal_statuses and occurrence.start_time > now
        ]
        group_entry.pop('occurrences', None)
        group_entry['sort_time'] = group_entry['latest_created_at']
        history_cards.append(group_entry)

    history_cards.sort(key=lambda item: item['sort_time'], reverse=True)

    return render(
        request,
        'users/booking_history.html',
        {
            'history_cards': history_cards,
            'current_time': now,
        },
    )


@login_required
@require_POST
def cancel_user_booking(request, booking_id):
    booking = get_object_or_404(
        Booking.objects.select_related('resource'),
        id=booking_id,
        user=request.user,
    )
    if booking.status in {'DENIED', 'CANCELLED', 'COMPLETED', 'NO_SHOW'}:
        messages.error(request, "This booking cannot be cancelled.")
        return redirect('booking_history')
    if booking.start_time <= timezone.now():
        messages.error(request, "Started bookings cannot be cancelled.")
        return redirect('booking_history')

    previous_status = booking.status
    booking.status = 'CANCELLED'
    booking.paused_previous_status = ''
    booking.save(update_fields=['status', 'paused_previous_status'])

    promoted = None
    if previous_status == 'APPROVED':
        promoted = promote_waitlisted_booking(booking.resource)
        _mark_waitlist_promotion_notification(promoted)

    send_notification(
        request.user,
        event_key='booking_status',
        message=f"Booking #{booking.id} was cancelled successfully.",
        email_subject="Booking Cancelled",
        email_body=f"Your booking for '{booking.resource.name}' was cancelled.",
    )

    admins = User.objects.filter(is_staff=True, is_superuser=True, is_active=True)
    for admin_user in admins:
        send_notification(
            admin_user,
            event_key='admin_alerts',
            message=f"{request.user.username} cancelled booking #{booking.id}.",
        )

    log_audit(
        action='booking.cancelled_by_user',
        actor=request.user,
        obj=booking,
        details=f"previous_status={previous_status}",
        request=request,
    )
    if promoted:
        log_audit(
            action='booking.waitlist_promoted_after_user_cancellation',
            actor=request.user,
            obj=promoted,
            details=f"trigger_booking={booking.id}",
            request=request,
        )
        messages.success(request, f"Booking cancelled. Waitlisted booking #{promoted.id} auto-approved.")
    else:
        messages.success(request, f"Booking #{booking.id} cancelled.")
    return redirect('booking_history')


@login_required
@require_POST
def accept_maintenance_reschedule(request, booking_id):
    booking = get_object_or_404(Booking.objects.select_related('resource'), id=booking_id, user=request.user)
    if booking.maintenance_reschedule_status != 'PENDING':
        messages.error(request, "No maintenance reschedule is pending for this booking.")
        return redirect('booking_history')

    suggested_start = booking.maintenance_suggested_start_time
    suggested_end = booking.maintenance_suggested_end_time
    original_start = booking.maintenance_original_start_time or booking.start_time
    original_end = booking.maintenance_original_end_time or booking.end_time
    duration = original_end - original_start
    now = timezone.now()

    if not suggested_start or not suggested_end:
        messages.error(request, "No suggested slot is available for this maintenance update.")
        return redirect('booking_history')

    slot_unavailable = any(
        [
            suggested_start < now,
            has_blackout_overlap(booking.resource, suggested_start, suggested_end),
            has_approved_overlap(
                booking.resource,
                suggested_start,
                suggested_end,
                exclude_booking_id=booking.id,
            ),
        ]
    )

    if slot_unavailable:
        recalculated = suggest_next_available_slot(
            booking.resource,
            duration,
            max(now, suggested_start),
            exclude_booking_id=booking.id,
            search_days=30,
        )
        if recalculated:
            booking.maintenance_suggested_start_time, booking.maintenance_suggested_end_time = recalculated
            booking.save(update_fields=['maintenance_suggested_start_time', 'maintenance_suggested_end_time'])
            messages.info(
                request,
                (
                    "The suggested slot was no longer available. "
                    "A new maintenance suggestion has been generated. Please confirm again."
                ),
            )
            return redirect('booking_history')

        booking.status = 'CANCELLED'
        booking.paused_previous_status = ''
        booking.maintenance_reschedule_status = 'DECLINED'
        booking.save(update_fields=['status', 'paused_previous_status', 'maintenance_reschedule_status'])
        send_notification(
            request.user,
            event_key='booking_status',
            message=(
                f"Booking #{booking.id} was cancelled because no suitable maintenance reschedule slot is available."
            ),
            email_subject="Booking Cancelled Due to Maintenance",
            email_body=(
                f"Booking #{booking.id} for '{booking.resource.name}' was cancelled because the suggested "
                "reschedule slot became unavailable and no equivalent alternative could be found."
            ),
        )
        messages.error(request, "No equivalent replacement slot was available. Booking cancelled.")
        return redirect('booking_history')

    quota_error = quota_validation_error(
        request.user,
        booking.department,
        suggested_start,
        exclude_booking_id=booking.id,
    )
    if quota_error:
        messages.error(request, quota_error)
        return redirect('booking_history')

    booking.start_time = suggested_start
    booking.end_time = suggested_end
    booking.status = 'APPROVED'
    booking.paused_previous_status = ''
    booking.maintenance_reschedule_status = 'ACCEPTED'
    booking.checked_in_at = None
    booking.checked_out_at = None
    booking.checked_in_by = None
    booking.no_show_marked = False
    booking.checkin_reminder_sent_at = None
    booking.ending_soon_alert_sent_at = None
    booking.save(
        update_fields=[
            'start_time',
            'end_time',
            'status',
            'paused_previous_status',
            'maintenance_reschedule_status',
            'checked_in_at',
            'checked_out_at',
            'checked_in_by',
            'no_show_marked',
            'checkin_reminder_sent_at',
            'ending_soon_alert_sent_at',
        ]
    )
    send_booking_approval_notification(
        booking,
        message=f"Maintenance reschedule accepted for booking #{booking.id}. Your updated slot is approved.",
        email_subject="Maintenance Reschedule Confirmed",
        email_body=(
            f"Your booking #{booking.id} for '{booking.resource.name}' was rescheduled due to maintenance.\n"
            f"New start: {timezone.localtime(booking.start_time).strftime('%b %d, %Y %H:%M')}\n"
            f"New end: {timezone.localtime(booking.end_time).strftime('%b %d, %Y %H:%M')}\n\n"
            "Your updated QR slip is attached."
        ),
        force_email=True,
    )
    log_audit(
        action='booking.maintenance_reschedule_accepted',
        actor=request.user,
        obj=booking,
        details=f"start={booking.start_time.isoformat()};end={booking.end_time.isoformat()}",
        request=request,
    )
    messages.success(request, f"Booking #{booking.id} rescheduled and approved.")
    return redirect('booking_history')


@login_required
@require_POST
def decline_maintenance_reschedule(request, booking_id):
    booking = get_object_or_404(Booking.objects.select_related('resource'), id=booking_id, user=request.user)
    if booking.maintenance_reschedule_status != 'PENDING':
        messages.error(request, "No maintenance reschedule is pending for this booking.")
        return redirect('booking_history')

    booking.status = 'CANCELLED'
    booking.paused_previous_status = ''
    booking.maintenance_reschedule_status = 'DECLINED'
    booking.save(update_fields=['status', 'paused_previous_status', 'maintenance_reschedule_status'])
    send_notification(
        request.user,
        event_key='booking_status',
        message=f"Booking #{booking.id} was cancelled based on your maintenance decision.",
        email_subject="Booking Cancelled",
        email_body=(
            f"Booking #{booking.id} for '{booking.resource.name}' has been cancelled as requested. "
            "You can submit a new booking anytime."
        ),
    )
    log_audit(
        action='booking.maintenance_reschedule_declined',
        actor=request.user,
        obj=booking,
        request=request,
    )
    messages.warning(request, f"Booking #{booking.id} cancelled.")
    return redirect('booking_history')


@login_required
def edit_booking(request, booking_id):
    booking = get_object_or_404(Booking.objects.select_related('resource'), id=booking_id, user=request.user)
    if booking.status in {'DENIED', 'CANCELLED', 'COMPLETED', 'NO_SHOW'}:
        messages.error(request, "This booking can no longer be edited.")
        return redirect('booking_history')
    # Waitlisted requests should remain reschedulable even if the original slot has passed.
    if booking.start_time <= timezone.now() and booking.status != 'WAITLIST':
        messages.error(request, "Started bookings cannot be rescheduled.")
        return redirect('booking_history')

    if request.method == 'POST':
        form = BookingEditForm(request.POST, instance=booking, resource=booking.resource)
        if form.is_valid():
            cleaned = form.cleaned_data
            start_time = cleaned['start_time']
            end_time = cleaned['end_time']

            quota_error = quota_validation_error(
                request.user,
                booking.department,
                start_time,
                exclude_booking_id=booking.id,
            )
            if quota_error:
                form.add_error(None, quota_error)
            elif has_blackout_overlap(booking.resource, start_time, end_time):
                form.add_error(None, "Selected slot overlaps a blackout/maintenance window.")
            else:
                has_overlap = has_approved_overlap(
                    booking.resource,
                    start_time,
                    end_time,
                    exclude_booking_id=booking.id,
                )
                if has_overlap and cleaned.get('join_waitlist_if_conflict'):
                    status = 'WAITLIST'
                elif has_overlap:
                    status = 'PENDING'
                elif is_low_risk_auto_approval(cleaned, start_time, end_time):
                    status = 'APPROVED'
                else:
                    status = 'PENDING'

                booking.start_time = start_time
                booking.end_time = end_time
                booking.purpose = cleaned['purpose']
                booking.purpose_description = cleaned.get('purpose_description', '')
                booking.status = status
                booking.priority_score = calculate_priority_score(request.user, cleaned['purpose'])
                booking.title = f"{booking.get_purpose_display()} - {booking.last_name}"
                booking.no_show_marked = False
                booking.checked_in_at = None
                booking.checked_out_at = None
                booking.checked_in_by = None
                booking.checkin_reminder_sent_at = None
                booking.ending_soon_alert_sent_at = None
                reset_maintenance_reschedule_fields(booking)
                booking.save()

                if booking.status == 'APPROVED':
                    send_booking_approval_notification(
                        booking,
                        message=f"Booking #{booking.id} was updated and approved.",
                        email_subject="Booking Updated and Approved",
                        email_body=(
                            f"Your booking for '{booking.resource.name}' was updated and approved. "
                            "Your latest QR slip is attached."
                        ),
                        force_email=True,
                    )
                else:
                    send_notification(
                        request.user,
                        event_key='booking_status',
                        message=f"Booking #{booking.id} was updated. New status: {booking.status}.",
                        email_subject="Booking Updated",
                        email_body=f"Your booking for '{booking.resource.name}' has been updated. New status: {booking.status}.",
                    )

                admins = User.objects.filter(is_staff=True, is_superuser=True, is_active=True)
                for admin_user in admins:
                    send_notification(
                        admin_user,
                        event_key='admin_alerts',
                        message=f"{request.user.username} rescheduled booking #{booking.id}.",
                    )

                log_audit(
                    action='booking.rescheduled',
                    actor=request.user,
                    obj=booking,
                    details=f"status={booking.status};start={booking.start_time.isoformat()};end={booking.end_time.isoformat()}",
                    request=request,
                )
                messages.success(request, f"Booking #{booking.id} was updated.")
                return redirect('booking_history')
    else:
        form = BookingEditForm(instance=booking, resource=booking.resource)

    return render(
        request,
        'booking/edit_booking.html',
        {
            'form': form,
            'booking': booking,
        },
    )


@login_required
def recurring_series(request):
    series_bookings = (
        Booking.objects.filter(user=request.user)
        .exclude(recurrence_group__isnull=True)
        .exclude(recurrence_group='')
        .select_related('resource')
        .order_by('recurrence_group', 'start_time')
    )
    grouped = {}
    for booking in series_bookings:
        grouped.setdefault(
            booking.recurrence_group,
            {
                'group': booking.recurrence_group,
                'resource': booking.resource,
                'recurrence_pattern': booking.get_recurrence_pattern_display(),
                'bookings': [],
                'is_paused': False,
                'has_manageable_occurrences': False,
            },
        )
        grouped[booking.recurrence_group]['bookings'].append(booking)
        if booking.is_series_paused:
            grouped[booking.recurrence_group]['is_paused'] = True
        if booking.status in {'PENDING', 'WAITLIST', 'APPROVED'}:
            grouped[booking.recurrence_group]['has_manageable_occurrences'] = True

    context = {'series': list(grouped.values())}
    return render(request, 'booking/recurring_series.html', context)


@login_required
def pause_recurrence_series(request, group_id):
    if request.method != 'POST':
        return redirect('recurring_series')

    future_bookings = Booking.objects.filter(
        user=request.user,
        recurrence_group=group_id,
        start_time__gte=timezone.now(),
    )
    for booking in future_bookings:
        if booking.status in {'PENDING', 'WAITLIST', 'APPROVED'}:
            booking.paused_previous_status = booking.status
            booking.status = 'CANCELLED'
        booking.is_series_paused = True
        booking.save(update_fields=['paused_previous_status', 'status', 'is_series_paused'])

    log_audit(
        action='booking.series_paused',
        actor=request.user,
        details=f"group={group_id};affected={future_bookings.count()}",
        request=request,
    )
    messages.info(request, f"Series {group_id} paused.")
    return redirect('recurring_series')


@login_required
def resume_recurrence_series(request, group_id):
    if request.method != 'POST':
        return redirect('recurring_series')

    future_bookings = Booking.objects.filter(
        user=request.user,
        recurrence_group=group_id,
        start_time__gte=timezone.now(),
        is_series_paused=True,
    )
    downgraded_count = 0
    for booking in future_bookings:
        if booking.paused_previous_status:
            restored_status = booking.paused_previous_status
            if restored_status == 'APPROVED':
                has_blackout = has_blackout_overlap(booking.resource, booking.start_time, booking.end_time)
                has_overlap = has_approved_overlap(
                    booking.resource,
                    booking.start_time,
                    booking.end_time,
                    exclude_booking_id=booking.id,
                )
                if has_blackout or has_overlap:
                    restored_status = 'WAITLIST'
                    downgraded_count += 1
            booking.status = restored_status
            booking.paused_previous_status = ''
        booking.is_series_paused = False
        booking.save(update_fields=['status', 'paused_previous_status', 'is_series_paused'])

    log_audit(
        action='booking.series_resumed',
        actor=request.user,
        details=(
            f"group={group_id};affected={future_bookings.count()};"
            f"downgraded_to_waitlist={downgraded_count}"
        ),
        request=request,
    )
    if downgraded_count:
        messages.warning(
            request,
            (
                f"Series {group_id} resumed. {downgraded_count} occurrence(s) moved to WAITLIST "
                "because the original slot now conflicts with blackout/approved bookings."
            ),
        )
    else:
        messages.success(request, f"Series {group_id} resumed.")
    return redirect('recurring_series')


@login_required
def cancel_recurrence_occurrence(request, booking_id):
    if request.method != 'POST':
        return redirect('recurring_series')

    booking = get_object_or_404(Booking, id=booking_id, user=request.user)
    if booking.status not in {'DENIED', 'CANCELLED', 'COMPLETED', 'NO_SHOW'}:
        booking.status = 'CANCELLED'
        booking.paused_previous_status = ''
        booking.save(update_fields=['status', 'paused_previous_status'])
        promoted = promote_waitlisted_booking(booking.resource)
        _mark_waitlist_promotion_notification(promoted)

    log_audit(
        action='booking.occurrence_cancelled',
        actor=request.user,
        obj=booking,
        request=request,
    )
    messages.warning(request, f"Occurrence #{booking.id} cancelled.")
    return redirect('recurring_series')


@login_required
def cancel_recurrence_series(request, group_id):
    if request.method != 'POST':
        return redirect('recurring_series')

    future_bookings = Booking.objects.filter(
        user=request.user,
        recurrence_group=group_id,
        start_time__gte=timezone.now(),
    )
    affected_resources = set()
    for booking in future_bookings:
        if booking.status not in {'DENIED', 'CANCELLED', 'COMPLETED', 'NO_SHOW'}:
            booking.status = 'CANCELLED'
            booking.paused_previous_status = ''
            booking.save(update_fields=['status', 'paused_previous_status'])
            affected_resources.add(booking.resource_id)

    for resource_id in affected_resources:
        resource = Resource.objects.filter(id=resource_id).first()
        if not resource:
            continue
        promoted = promote_waitlisted_booking(resource)
        _mark_waitlist_promotion_notification(promoted)

    log_audit(
        action='booking.series_cancelled',
        actor=request.user,
        details=f"group={group_id};affected={future_bookings.count()}",
        request=request,
    )
    messages.warning(request, f"Series {group_id} cancelled for upcoming occurrences.")
    return redirect('recurring_series')


@login_required
def booking_qr(request, booking_id):
    booking = get_object_or_404(Booking.objects.select_related('resource'), id=booking_id, user=request.user)
    validation_token = get_booking_validation_token(booking)
    is_series_qr = bool((booking.recurrence_group or '').strip())
    series_occurrence_count = 0
    series_start = None
    series_end = None
    if is_series_qr:
        series_bookings = list(
            Booking.objects.filter(user=request.user, recurrence_group=booking.recurrence_group).order_by('start_time')
        )
        series_occurrence_count = len(series_bookings)
        if series_bookings:
            series_start = series_bookings[0].start_time
            series_end = series_bookings[-1].end_time
    return render(
        request,
        'booking/booking_qr.html',
        {
            'booking': booking,
            'validation_token': validation_token,
            'is_series_qr': is_series_qr,
            'series_occurrence_count': series_occurrence_count,
            'series_start': series_start,
            'series_end': series_end,
            'checkin_endpoint': request.build_absolute_uri(reverse('process_checkin_action')),
        },
    )


@login_required
@require_POST
def resend_qr_slip_email(request, booking_id):
    booking = get_object_or_404(
        Booking.objects.select_related('resource', 'user'),
        id=booking_id,
        user=request.user,
    )
    fallback_url = reverse('booking_qr', args=[booking.id])

    if booking.status != 'APPROVED':
        messages.error(request, "QR slip email can only be resent for approved bookings.")
        return _safe_next_redirect(request, fallback_url)

    recipient_email = (booking.user.email or '').strip()
    if not recipient_email:
        messages.error(request, "No email is set on your account. Update your profile email and try again.")
        return _safe_next_redirect(request, fallback_url)

    validation_token = get_booking_validation_token(booking)
    send_booking_approval_notification(
        booking,
        message=f"QR slip email re-sent for booking #{booking.id}.",
        email_subject="Booking QR Slip Re-Sent",
        email_body=(
            f"Here is your QR slip again for booking #{booking.id} ({booking.resource.name}).\n"
            f"Start: {timezone.localtime(booking.start_time).strftime('%b %d, %Y %H:%M')}\n"
            f"End: {timezone.localtime(booking.end_time).strftime('%b %d, %Y %H:%M')}\n"
            f"Token: {validation_token}\n\n"
            "Your QR slip PDF is attached."
        ),
        force_email=True,
    )
    log_audit(
        action='booking.qr_slip_email_resent',
        actor=request.user,
        obj=booking,
        details=f"recipient={recipient_email}",
        request=request,
    )
    messages.success(request, f"QR slip email re-sent to {recipient_email}.")
    return _safe_next_redirect(request, fallback_url)


@login_required
def calendar_view(request):
    return render(
        request,
        'booking/calendar.html',
        {
            'calendar_default_date': timezone.localdate().isoformat(),
        },
    )


@login_required
def bookings_feed(request):
    feed_start = _parse_iso_datetime((request.GET.get('start') or '').strip())
    feed_end = _parse_iso_datetime((request.GET.get('end') or '').strip())

    if request.user.is_staff and request.user.is_superuser:
        queryset = Booking.objects.select_related('resource', 'user').all()
    else:
        queryset = Booking.objects.select_related('resource', 'user').filter(user=request.user)
    queryset = queryset.exclude(status__in=['DENIED', 'CANCELLED', 'NO_SHOW'])
    if feed_start and feed_end:
        queryset = queryset.filter(start_time__lt=feed_end, end_time__gt=feed_start)

    events = []
    status_colors = {
        'APPROVED': '#198754',
        'PENDING': '#ffc107',
        'WAITLIST': '#fd7e14',
        'DENIED': '#dc3545',
        'CANCELLED': '#6c757d',
        'COMPLETED': '#0dcaf0',
        'NO_SHOW': '#6610f2',
    }
    for booking in queryset:
        events.append(
            {
                'id': booking.id,
                'title': f"{booking.resource.name} ({booking.status})",
                'start': booking.start_time.isoformat(),
                'end': booking.end_time.isoformat(),
                'color': status_colors.get(booking.status, '#0d6efd'),
                'extendedProps': {
                    'user': booking.user.username,
                    'purpose': booking.get_purpose_display(),
                    'status': booking.status,
                    'recurrence_group': booking.recurrence_group or '',
                },
            }
        )

    blackout_qs = ResourceBlackout.objects.select_related('resource').filter(
        is_active=True,
        resource__is_active=True,
    )
    if feed_start and feed_end:
        blackout_qs = blackout_qs.filter(start_time__lt=feed_end, end_time__gt=feed_start)
    for blackout in blackout_qs:
        events.append(
            {
                'id': f"blackout-{blackout.id}",
                'title': f"{blackout.resource.name} (MAINTENANCE)",
                'start': blackout.start_time.isoformat(),
                'end': blackout.end_time.isoformat(),
                'color': '#dc3545',
                'classNames': ['calendar-maintenance-event'],
                'extendedProps': {
                    'status': 'MAINTENANCE',
                    'resource': blackout.resource.name,
                    'reason': (blackout.reason or '').strip(),
                    'is_blackout': True,
                },
            }
        )

    return JsonResponse(events, safe=False)


def _api_request_user(request):
    return getattr(request, 'api_user', None) or request.user


@api_auth_required
def api_resources(request):
    resources = Resource.objects.filter(is_active=True).values(
        'id',
        'name',
        'resource_type',
        'capacity',
        'location',
        'has_av_equipment',
    )
    return JsonResponse({'resources': list(resources)})


@api_auth_required
def api_bookings(request):
    api_user = _api_request_user(request)
    if api_user.is_staff and api_user.is_superuser:
        bookings = Booking.objects.select_related('resource', 'user').all()
    else:
        bookings = Booking.objects.select_related('resource', 'user').filter(user=api_user)

    payload = [
        {
            'id': booking.id,
            'resource': booking.resource.name,
            'user': booking.user.username,
            'purpose': booking.get_purpose_display(),
            'status': booking.status,
            'priority_score': booking.priority_score,
            'start_time': booking.start_time.isoformat(),
            'end_time': booking.end_time.isoformat(),
            'recurrence_group': booking.recurrence_group,
        }
        for booking in bookings
    ]
    return JsonResponse({'bookings': payload})


@login_required
def export_my_bookings_ics(request):
    bookings = (
        Booking.objects.filter(user=request.user)
        .exclude(status__in=['DENIED', 'CANCELLED', 'NO_SHOW'])
        .order_by('start_time')
    )
    response = HttpResponse(content_type='text/calendar')
    response['Content-Disposition'] = 'attachment; filename="my_bookings.ics"'

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//AcademicResourceSystem//EN",
    ]
    for booking in bookings:
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:booking-{booking.id}@ars.local",
                f"DTSTAMP:{timezone.now().strftime('%Y%m%dT%H%M%SZ')}",
                f"DTSTART:{booking.start_time.strftime('%Y%m%dT%H%M%SZ')}",
                f"DTEND:{booking.end_time.strftime('%Y%m%dT%H%M%SZ')}",
                f"SUMMARY:{booking.resource.name} ({booking.get_purpose_display()})",
                f"DESCRIPTION:Status={booking.status}; Requested by {booking.user.username}",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    response.write("\r\n".join(lines))
    return response


@login_required
def export_my_bookings_csv(request):
    bookings = Booking.objects.filter(user=request.user).order_by('-start_time')
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="my_bookings.csv"'
    writer = csv.writer(response)
    writer.writerow(['ID', 'Resource', 'Purpose', 'Status', 'Start', 'End', 'Priority', 'Series'])
    for booking in bookings:
        writer.writerow(
            [
                booking.id,
                booking.resource.name,
                booking.get_purpose_display(),
                booking.status,
                booking.start_time.isoformat(),
                booking.end_time.isoformat(),
                booking.priority_score,
                booking.recurrence_group or '',
            ]
        )
    return response
