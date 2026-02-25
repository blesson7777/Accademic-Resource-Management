from datetime import datetime, time, timedelta
from io import BytesIO

from django.utils import timezone

from booking.models import Booking, BookingPolicy, ResourceBlackout


ACTIVE_LIMIT_STATUSES = ['PENDING', 'WAITLIST', 'APPROVED']
NO_SHOW_GRACE_MINUTES = 10
EARLY_CHECKIN_WINDOW_MINUTES = 10
SLOT_ENDING_SOON_MINUTES = 10


def get_booking_policy():
    return BookingPolicy.get_active()


def calculate_priority_score(user, purpose):
    role = 'STUDENT'
    if user.is_superuser:
        role = 'ADMIN'
    elif user.is_staff:
        role = 'STAFF'
    elif hasattr(user, 'profile'):
        role = user.profile.role or 'STUDENT'

    role_scores = {
        'ADMIN': 100,
        'STAFF': 70,
        'STUDENT': 40,
    }
    purpose_scores = {
        'EXAM': 40,
        'CLASS': 25,
        'EVENT': 15,
        'CLUB': 10,
        'OTHER': 5,
    }
    return role_scores.get(role, 40) + purpose_scores.get(purpose, 0)


def get_approved_conflicts(resource, start_time, end_time, exclude_booking_id=None):
    queryset = Booking.objects.filter(
        resource=resource,
        status='APPROVED',
        start_time__lt=end_time,
        end_time__gt=start_time,
    )
    if exclude_booking_id:
        queryset = queryset.exclude(id=exclude_booking_id)
    return queryset


def has_approved_overlap(resource, start_time, end_time, exclude_booking_id=None):
    return get_approved_conflicts(resource, start_time, end_time, exclude_booking_id).exists()


def has_blackout_overlap(resource, start_time, end_time):
    return ResourceBlackout.objects.filter(
        resource=resource,
        is_active=True,
        start_time__lt=end_time,
        end_time__gt=start_time,
    ).exists()


def quota_validation_error(user, department_code, start_time, exclude_booking_id=None):
    policy = get_booking_policy()
    active_statuses = ACTIVE_LIMIT_STATUSES

    user_daily_qs = Booking.objects.filter(
        user=user,
        status__in=active_statuses,
        start_time__date=start_time.date(),
    )
    if exclude_booking_id:
        user_daily_qs = user_daily_qs.exclude(id=exclude_booking_id)
    if user_daily_qs.count() >= policy.user_daily_limit:
        return f"Daily booking limit reached. Max {policy.user_daily_limit} active requests per day."

    week_start_date = (start_time - timedelta(days=start_time.weekday())).date()
    week_end_date = week_start_date + timedelta(days=7)
    user_weekly_qs = Booking.objects.filter(
        user=user,
        status__in=active_statuses,
        start_time__date__gte=week_start_date,
        start_time__date__lt=week_end_date,
    )
    if exclude_booking_id:
        user_weekly_qs = user_weekly_qs.exclude(id=exclude_booking_id)
    if user_weekly_qs.count() >= policy.user_weekly_limit:
        return f"Weekly booking limit reached. Max {policy.user_weekly_limit} active requests per week."

    if department_code:
        dept_daily_qs = Booking.objects.filter(
            department=department_code,
            status__in=active_statuses,
            start_time__date=start_time.date(),
        )
        if exclude_booking_id:
            dept_daily_qs = dept_daily_qs.exclude(id=exclude_booking_id)
        if dept_daily_qs.count() >= policy.department_daily_limit:
            return (
                f"Department daily quota reached for {department_code}. "
                f"Max {policy.department_daily_limit} active requests per day."
            )

        dept_weekly_qs = Booking.objects.filter(
            department=department_code,
            status__in=active_statuses,
            start_time__date__gte=week_start_date,
            start_time__date__lt=week_end_date,
        )
        if exclude_booking_id:
            dept_weekly_qs = dept_weekly_qs.exclude(id=exclude_booking_id)
        if dept_weekly_qs.count() >= policy.department_weekly_limit:
            return (
                f"Department weekly quota reached for {department_code}. "
                f"Max {policy.department_weekly_limit} active requests per week."
            )

    return None


def is_low_risk_auto_approval(cleaned_data, start_time, end_time):
    policy = get_booking_policy()
    duration = end_time - start_time
    return cleaned_data.get('purpose') == 'CLASS' and duration <= timedelta(hours=policy.auto_approve_duration_hours)


def build_occurrences(start_time, end_time, is_recurring, pattern, count):
    occurrences = [(start_time, end_time)]
    if not is_recurring or pattern == 'NONE':
        return occurrences

    delta = timedelta(days=1) if pattern == 'DAILY' else timedelta(days=7)
    for idx in range(1, count):
        occurrences.append((start_time + (delta * idx), end_time + (delta * idx)))
    return occurrences


def _merge_time_ranges(ranges):
    if not ranges:
        return []

    sorted_ranges = sorted(ranges, key=lambda item: item[0])
    merged = [sorted_ranges[0]]
    for current_start, current_end in sorted_ranges[1:]:
        last_start, last_end = merged[-1]
        if current_start <= last_end:
            merged[-1] = (last_start, max(last_end, current_end))
            continue
        merged.append((current_start, current_end))
    return merged


def _resource_window_for_date(resource, target_date):
    window_start_time = resource.available_from or time(0, 0)
    window_end_time = resource.available_to or time(23, 59)
    window_start = timezone.make_aware(datetime.combine(target_date, window_start_time))
    window_end = timezone.make_aware(datetime.combine(target_date, window_end_time))
    return window_start, window_end


def get_resource_daily_availability(resource, target_date, *, exclude_booking_id=None, now=None):
    if not resource or not target_date:
        return {
            'window_start': None,
            'window_end': None,
            'effective_start': None,
            'free_periods': [],
            'blocked_periods': [],
        }

    window_start, window_end = _resource_window_for_date(resource, target_date)
    if window_end <= window_start:
        return {
            'window_start': window_start,
            'window_end': window_end,
            'effective_start': window_start,
            'free_periods': [],
            'blocked_periods': [],
        }

    now = now or timezone.now()
    effective_start = window_start
    if target_date == timezone.localdate(now) and now > window_start:
        rounded_now = now.replace(second=0, microsecond=0)
        if now.second or now.microsecond:
            rounded_now += timedelta(minutes=1)
        effective_start = rounded_now

    if effective_start >= window_end:
        return {
            'window_start': window_start,
            'window_end': window_end,
            'effective_start': effective_start,
            'free_periods': [],
            'blocked_periods': [],
        }

    approved_qs = Booking.objects.filter(
        resource=resource,
        status='APPROVED',
        start_time__lt=window_end,
        end_time__gt=effective_start,
    )
    if exclude_booking_id:
        approved_qs = approved_qs.exclude(id=exclude_booking_id)

    blackout_qs = ResourceBlackout.objects.filter(
        resource=resource,
        is_active=True,
        start_time__lt=window_end,
        end_time__gt=effective_start,
    )

    blocked_ranges = []
    for start_time, end_time in approved_qs.values_list('start_time', 'end_time'):
        blocked_ranges.append((max(start_time, effective_start), min(end_time, window_end)))
    for start_time, end_time in blackout_qs.values_list('start_time', 'end_time'):
        blocked_ranges.append((max(start_time, effective_start), min(end_time, window_end)))

    blocked_ranges = [slot for slot in blocked_ranges if slot[0] < slot[1]]
    merged_blocked = _merge_time_ranges(blocked_ranges)

    free_periods = []
    cursor = effective_start
    for blocked_start, blocked_end in merged_blocked:
        if blocked_start > cursor:
            free_periods.append((cursor, blocked_start))
        cursor = max(cursor, blocked_end)
    if cursor < window_end:
        free_periods.append((cursor, window_end))

    return {
        'window_start': window_start,
        'window_end': window_end,
        'effective_start': effective_start,
        'free_periods': free_periods,
        'blocked_periods': merged_blocked,
    }


def suggest_next_available_slot(resource, duration, start_from, *, exclude_booking_id=None, search_days=30):
    if not resource or not duration or duration <= timedelta(0) or not start_from:
        return None

    now = timezone.now()
    start_cursor = start_from
    if timezone.is_naive(start_cursor):
        start_cursor = timezone.make_aware(start_cursor, timezone.get_current_timezone())
    if start_cursor < now:
        start_cursor = now
    start_cursor = start_cursor.replace(second=0, microsecond=0)
    if start_from.second or start_from.microsecond:
        start_cursor += timedelta(minutes=1)

    for day_offset in range(search_days + 1):
        target_date = (start_cursor + timedelta(days=day_offset)).date()
        daily = get_resource_daily_availability(
            resource,
            target_date,
            exclude_booking_id=exclude_booking_id,
            now=now,
        )
        for free_start, free_end in daily['free_periods']:
            candidate_start = max(free_start, start_cursor) if day_offset == 0 else free_start
            candidate_end = candidate_start + duration
            if candidate_end <= free_end:
                return candidate_start, candidate_end
    return None


def reset_maintenance_reschedule_fields(booking):
    booking.maintenance_reschedule_status = 'NONE'
    booking.maintenance_original_start_time = None
    booking.maintenance_original_end_time = None
    booking.maintenance_suggested_start_time = None
    booking.maintenance_suggested_end_time = None


def apply_blackout_to_existing_bookings(blackout):
    if not blackout or not blackout.resource_id:
        return {
            'impacted_count': 0,
            'moved_to_waitlist_count': 0,
            'waitlist_suggestion_count': 0,
            'cancelled_count': 0,
        }

    from core.notifications import send_notification

    now = timezone.now()
    impacted = list(
        Booking.objects.select_related('user', 'resource')
        .filter(
            resource=blackout.resource,
            status__in=['APPROVED', 'WAITLIST'],
            start_time__lt=blackout.end_time,
            end_time__gt=max(now, blackout.start_time),
        )
        .order_by('start_time')
    )

    summary = {
        'impacted_count': len(impacted),
        'moved_to_waitlist_count': 0,
        'waitlist_suggestion_count': 0,
        'cancelled_count': 0,
    }
    blackout_label = (
        f"{_format_slot_datetime(blackout.start_time)} to {_format_slot_datetime(blackout.end_time)}"
    )

    for booking in impacted:
        duration = booking.end_time - booking.start_time
        original_status = booking.status
        search_from = max(blackout.end_time, now)
        suggestion = suggest_next_available_slot(
            booking.resource,
            duration,
            search_from,
            exclude_booking_id=booking.id,
            search_days=30,
        )

        booking.maintenance_original_start_time = booking.start_time
        booking.maintenance_original_end_time = booking.end_time

        if suggestion:
            suggested_start, suggested_end = suggestion
            booking.maintenance_suggested_start_time = suggested_start
            booking.maintenance_suggested_end_time = suggested_end
            booking.maintenance_reschedule_status = 'PENDING'
            if original_status == 'APPROVED':
                booking.status = 'WAITLIST'
                booking.paused_previous_status = 'APPROVED'
                summary['moved_to_waitlist_count'] += 1
            else:
                summary['waitlist_suggestion_count'] += 1
            booking.save(
                update_fields=[
                    'status',
                    'paused_previous_status',
                    'maintenance_original_start_time',
                    'maintenance_original_end_time',
                    'maintenance_suggested_start_time',
                    'maintenance_suggested_end_time',
                    'maintenance_reschedule_status',
                ]
            )
            send_notification(
                booking.user,
                event_key='booking_status',
                force_in_app=True,
                force_email=True,
                message=(
                    f"Maintenance update for booking #{booking.id}: "
                    f"suggested slot {_format_slot_datetime(suggested_start)} to {_format_slot_datetime(suggested_end)}. "
                    "Please accept or cancel from Booking History."
                ),
                email_subject='Maintenance Reschedule Suggestion',
                email_body=(
                    f"Booking #{booking.id} for '{booking.resource.name}' overlaps a maintenance window "
                    f"({blackout_label}).\n\n"
                    f"Original slot: {_format_slot_datetime(booking.maintenance_original_start_time)} to "
                    f"{_format_slot_datetime(booking.maintenance_original_end_time)}\n"
                    f"Suggested slot: {_format_slot_datetime(suggested_start)} to {_format_slot_datetime(suggested_end)}\n\n"
                    "Open Booking History and confirm the suggested reschedule. "
                    "If you decline, this booking will remain cancelled."
                ),
            )
        else:
            booking.maintenance_suggested_start_time = None
            booking.maintenance_suggested_end_time = None
            booking.maintenance_reschedule_status = 'DECLINED'
            booking.status = 'CANCELLED'
            booking.paused_previous_status = ''
            booking.save(
                update_fields=[
                    'status',
                    'paused_previous_status',
                    'maintenance_original_start_time',
                    'maintenance_original_end_time',
                    'maintenance_suggested_start_time',
                    'maintenance_suggested_end_time',
                    'maintenance_reschedule_status',
                ]
            )
            summary['cancelled_count'] += 1
            send_notification(
                booking.user,
                event_key='booking_status',
                force_in_app=True,
                force_email=True,
                message=(
                    f"Booking #{booking.id} was cancelled due to maintenance on '{booking.resource.name}' "
                    "because no equal-duration slot was available."
                ),
                email_subject='Booking Cancelled Due to Maintenance',
                email_body=(
                    f"Booking #{booking.id} for '{booking.resource.name}' overlaps a maintenance window "
                    f"({blackout_label}).\n\n"
                    f"Original slot: {_format_slot_datetime(booking.maintenance_original_start_time)} to "
                    f"{_format_slot_datetime(booking.maintenance_original_end_time)}\n"
                    "No equivalent alternative slot was available in the next scheduling window, so the booking "
                    "was cancelled automatically."
                ),
            )

    return summary


def promote_waitlisted_booking(resource):
    waitlisted = Booking.objects.filter(
        resource=resource,
        status='WAITLIST',
        is_series_paused=False,
    ).order_by('-priority_score', 'created_at')

    for candidate in waitlisted:
        if candidate.maintenance_reschedule_status == 'PENDING':
            continue
        if has_blackout_overlap(resource, candidate.start_time, candidate.end_time):
            continue
        has_overlap = Booking.objects.filter(
            resource=resource,
            status='APPROVED',
            start_time__lt=candidate.end_time,
            end_time__gt=candidate.start_time,
        ).exclude(id=candidate.id).exists()
        if has_overlap:
            continue
        candidate.status = 'APPROVED'
        candidate.paused_previous_status = ''
        candidate.checkin_reminder_sent_at = None
        candidate.ending_soon_alert_sent_at = None
        candidate.save(
            update_fields=[
                'status',
                'paused_previous_status',
                'checkin_reminder_sent_at',
                'ending_soon_alert_sent_at',
            ]
        )
        return candidate
    return None


def mark_checkin_reminder_alerts(window_minutes=EARLY_CHECKIN_WINDOW_MINUTES):
    now = timezone.now()
    threshold = now + timedelta(minutes=window_minutes)
    queryset = Booking.objects.filter(
        status='APPROVED',
        checked_in_at__isnull=True,
        checked_out_at__isnull=True,
        start_time__gt=now,
        start_time__lte=threshold,
        checkin_reminder_sent_at__isnull=True,
    )
    candidates = list(queryset.select_related('user', 'resource'))
    reminders = []
    for booking in candidates:
        claimed = Booking.objects.filter(
            id=booking.id,
            status='APPROVED',
            checked_in_at__isnull=True,
            checked_out_at__isnull=True,
            start_time__gt=now,
            start_time__lte=threshold,
            checkin_reminder_sent_at__isnull=True,
        ).update(checkin_reminder_sent_at=now)
        if claimed:
            booking.checkin_reminder_sent_at = now
            reminders.append(booking)
    return reminders


def mark_slot_ending_soon_alerts(window_minutes=SLOT_ENDING_SOON_MINUTES):
    now = timezone.now()
    threshold = now + timedelta(minutes=window_minutes)
    queryset = Booking.objects.filter(
        status='APPROVED',
        checked_in_at__isnull=False,
        checked_out_at__isnull=True,
        end_time__gt=now,
        end_time__lte=threshold,
        ending_soon_alert_sent_at__isnull=True,
    )
    candidates = list(queryset.select_related('user', 'resource'))
    alerts = []
    for booking in candidates:
        claimed = Booking.objects.filter(
            id=booking.id,
            status='APPROVED',
            checked_in_at__isnull=False,
            checked_out_at__isnull=True,
            end_time__gt=now,
            end_time__lte=threshold,
            ending_soon_alert_sent_at__isnull=True,
        ).update(ending_soon_alert_sent_at=now)
        if claimed:
            booking.ending_soon_alert_sent_at = now
            alerts.append(booking)
    return alerts


def mark_no_shows():
    now = timezone.now()
    threshold = now - timedelta(minutes=NO_SHOW_GRACE_MINUTES)
    queryset = Booking.objects.filter(
        status='APPROVED',
        checked_in_at__isnull=True,
        no_show_marked=False,
        start_time__lte=threshold,
    )
    candidates = list(queryset.select_related('user', 'resource'))
    marked = []
    for booking in candidates:
        claimed = Booking.objects.filter(
            id=booking.id,
            status='APPROVED',
            checked_in_at__isnull=True,
            no_show_marked=False,
            start_time__lte=threshold,
        ).update(status='NO_SHOW', no_show_marked=True)
        if claimed:
            booking.status = 'NO_SHOW'
            booking.no_show_marked = True
            marked.append(booking)
    return marked


def mark_auto_checkouts():
    now = timezone.now()
    queryset = Booking.objects.filter(
        status='APPROVED',
        checked_in_at__isnull=False,
        checked_out_at__isnull=True,
        end_time__lte=now,
    )
    candidates = list(queryset.select_related('user', 'resource'))
    auto_checked_out = []
    for booking in candidates:
        claimed = Booking.objects.filter(
            id=booking.id,
            status='APPROVED',
            checked_in_at__isnull=False,
            checked_out_at__isnull=True,
            end_time__lte=now,
        ).update(checked_out_at=now, status='COMPLETED')
        if claimed:
            booking.checked_out_at = now
            booking.status = 'COMPLETED'
            auto_checked_out.append(booking)
    return auto_checked_out


def can_check_in(booking):
    if booking.status != 'APPROVED':
        return False
    if booking.checked_in_at:
        return False

    now = timezone.now()
    checkin_start = booking.start_time - timedelta(minutes=EARLY_CHECKIN_WINDOW_MINUTES)
    return checkin_start <= now <= booking.end_time


def can_check_out(booking):
    if booking.status not in {'APPROVED', 'COMPLETED'}:
        return False
    if not booking.checked_in_at or booking.checked_out_at:
        return False
    return True


def get_booking_validation_token(booking):
    if not booking:
        return ''
    recurrence_group = (booking.recurrence_group or '').strip()
    if recurrence_group:
        return f"series:{recurrence_group}"
    return (booking.check_in_token or '').strip()


def _format_slot_datetime(value):
    if not value:
        return '-'
    localized = timezone.localtime(value) if timezone.is_aware(value) else value
    return localized.strftime('%b %d, %Y %H:%M')


def _format_slot_date(value):
    if not value:
        return '-'
    localized = timezone.localtime(value) if timezone.is_aware(value) else value
    return localized.strftime('%b %d, %Y')


def build_booking_qr_pdf(booking, token_value=None):
    token_value = (token_value or get_booking_validation_token(booking) or '').strip()
    if not booking or not token_value:
        return None

    try:
        from reportlab.graphics import renderPDF
        from reportlab.graphics.barcode import qr as qr_code
        from reportlab.graphics.shapes import Drawing
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas
    except Exception:
        return None

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    page_width, page_height = A4
    margin = 40

    pdf.setTitle(f"Booking {booking.id} QR Slip")
    pdf.setStrokeColor(colors.HexColor('#0AAFC8'))
    pdf.setFillColor(colors.HexColor('#F5FDFF'))
    pdf.roundRect(margin, margin, page_width - (margin * 2), page_height - (margin * 2), 12, stroke=1, fill=1)

    header_y = page_height - margin - 44
    pdf.setFillColor(colors.HexColor('#0D243D'))
    pdf.setFont('Helvetica-Bold', 17)
    pdf.drawString(margin + 22, header_y, 'Academic Resource System')
    pdf.setFont('Helvetica', 11)
    pdf.drawString(margin + 22, header_y - 18, 'Booking Approval QR Slip')

    pdf.setFont('Helvetica-Bold', 10)
    pdf.setFillColor(colors.HexColor('#147A3D'))
    pdf.drawString(page_width - margin - 110, header_y - 2, 'STATUS: APPROVED')

    fields = [
        ('Booking ID', f"#{booking.id}"),
        ('Resource', booking.resource.name if booking.resource_id else '-'),
        ('Booked By', booking.user.get_full_name().strip() or booking.user.username),
        ('Date', _format_slot_date(booking.start_time)),
        ('Start Time', _format_slot_datetime(booking.start_time)),
        ('End Time', _format_slot_datetime(booking.end_time)),
        ('Purpose', booking.get_purpose_display()),
        ('Series Token' if booking.recurrence_group else 'Token', token_value),
    ]

    left_x = margin + 22
    right_x = page_width - margin - 210
    row_y = header_y - 56
    row_height = 23

    pdf.setFillColor(colors.HexColor('#1A2E40'))
    for label, value in fields:
        pdf.setFont('Helvetica-Bold', 9)
        pdf.drawString(left_x, row_y, f'{label}:')
        pdf.setFont('Helvetica', 10)
        text_value = str(value)
        if label.endswith('Token') and len(text_value) > 48:
            text_value = text_value[:48] + '...'
        pdf.drawString(left_x + 90, row_y, text_value)
        row_y -= row_height

    qr_size = 165
    qr_widget = qr_code.QrCodeWidget(token_value)
    min_x, min_y, max_x, max_y = qr_widget.getBounds()
    qr_width = max_x - min_x
    qr_height = max_y - min_y
    qr_drawing = Drawing(
        qr_size,
        qr_size,
        transform=[qr_size / qr_width, 0, 0, qr_size / qr_height, 0, 0],
    )
    qr_drawing.add(qr_widget)
    renderPDF.draw(qr_drawing, pdf, right_x, header_y - 210)

    pdf.setFont('Helvetica', 9)
    pdf.setFillColor(colors.HexColor('#284A66'))
    pdf.drawString(right_x, header_y - 226, 'Scan this QR at the check-in desk.')

    footer_y = margin + 26
    pdf.setStrokeColor(colors.HexColor('#C2E5EF'))
    pdf.line(margin + 20, footer_y + 18, page_width - margin - 20, footer_y + 18)
    pdf.setFont('Helvetica', 9)
    pdf.setFillColor(colors.HexColor('#3B5268'))
    pdf.drawString(
        margin + 22,
        footer_y,
        f"Generated on {_format_slot_datetime(timezone.now())} | Keep this slip for check-in/check-out validation.",
    )

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def send_booking_approval_notification(
    booking,
    *,
    event_key='booking_status',
    message=None,
    email_subject='Booking Approved',
    email_body=None,
    force_in_app=False,
    force_email=True,
):
    if not booking or not booking.user:
        return

    from core.notifications import send_notification

    token_value = get_booking_validation_token(booking)
    notification_message = message or f"Your booking for '{booking.resource.name}' has been approved."
    default_email_body = (
        f"Your booking #{booking.id} for '{booking.resource.name}' has been approved.\n"
        f"Start: {_format_slot_datetime(booking.start_time)}\n"
        f"End: {_format_slot_datetime(booking.end_time)}\n"
        f"Token: {token_value}\n\n"
        "Your QR slip is attached as a PDF."
    )
    qr_pdf = build_booking_qr_pdf(booking, token_value=token_value)
    attachments = []
    if qr_pdf:
        attachment_name = (
            f"booking-series-{booking.recurrence_group}-qr-slip.pdf"
            if booking.recurrence_group
            else f"booking-{booking.id}-qr-slip.pdf"
        )
        attachments.append(
            (
                attachment_name,
                qr_pdf,
                'application/pdf',
            )
        )

    send_notification(
        booking.user,
        event_key=event_key,
        message=notification_message,
        email_subject=email_subject,
        email_body=email_body or default_email_body,
        force_in_app=force_in_app,
        force_email=force_email,
        attachments=attachments,
    )
