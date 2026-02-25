from datetime import datetime, time, timedelta
from io import StringIO

from django.contrib.auth.models import User
from django.core import mail
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from booking.models import Booking, Resource, ResourceBlackout
from booking.services import (
    EARLY_CHECKIN_WINDOW_MINUTES,
    NO_SHOW_GRACE_MINUTES,
    SLOT_ENDING_SOON_MINUTES,
    promote_waitlisted_booking,
)
from core.models import Department, Notification, Profile


class AdminBookingWorkflowTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_user(
            username='admin',
            password='pass12345',
            is_staff=True,
            is_superuser=True,
            is_active=True,
        )
        self.request_user = User.objects.create_user(
            username='requester',
            password='pass12345',
            is_active=True,
        )
        self.resource = Resource.objects.create(
            name='Seminar Hall A',
            resource_type='HALL',
            capacity=100,
            location='Main Block',
            is_active=True,
        )

    def test_update_booking_status_requires_post(self):
        start = timezone.now() + timedelta(hours=2)
        booking = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='User',
            department='CSE',
            id_number='ID100',
            purpose='EVENT',
            purpose_description='Guest lecture',
            title='Guest lecture',
            start_time=start,
            end_time=start + timedelta(hours=2),
            status='PENDING',
        )
        self.client.force_login(self.admin_user)

        response = self.client.get(reverse('update_booking_status', args=[booking.id, 'approve']))

        self.assertEqual(response.status_code, 405)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'PENDING')

    def test_approve_booking_blocks_overlap(self):
        now = timezone.now()
        approved = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='User',
            department='CSE',
            id_number='ID101',
            purpose='CLASS',
            purpose_description='Existing class',
            title='Existing class',
            start_time=now + timedelta(days=1, hours=9),
            end_time=now + timedelta(days=1, hours=11),
            status='APPROVED',
        )
        pending = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='User',
            department='CSE',
            id_number='ID102',
            purpose='EVENT',
            purpose_description='Overlapping event',
            title='Overlap request',
            start_time=approved.start_time + timedelta(minutes=30),
            end_time=approved.end_time + timedelta(minutes=30),
            status='PENDING',
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(reverse('update_booking_status', args=[pending.id, 'approve']))

        self.assertEqual(response.status_code, 302)
        pending.refresh_from_db()
        self.assertEqual(pending.status, 'PENDING')
        self.assertFalse(
            Notification.objects.filter(
                user=self.request_user,
                message__contains="has been approved"
            ).exists()
        )

    def test_approve_booking_sends_notification(self):
        start = timezone.now() + timedelta(days=1, hours=3)
        pending = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='User',
            department='CSE',
            id_number='ID103',
            purpose='EVENT',
            purpose_description='Conference',
            title='Conference',
            start_time=start,
            end_time=start + timedelta(hours=2),
            status='PENDING',
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(reverse('update_booking_status', args=[pending.id, 'approve']))

        self.assertEqual(response.status_code, 302)
        pending.refresh_from_db()
        self.assertEqual(pending.status, 'APPROVED')
        self.assertTrue(
            Notification.objects.filter(
                user=self.request_user,
                message__contains="has been approved"
            ).exists()
        )

    def test_admin_approve_booking_blocked_by_blackout_window(self):
        start = timezone.now() + timedelta(days=2, hours=3)
        pending = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='User',
            department='CSE',
            id_number='ID-BLK1',
            purpose='EVENT',
            purpose_description='Blackout overlap',
            title='Blackout overlap',
            start_time=start,
            end_time=start + timedelta(hours=2),
            status='PENDING',
        )
        ResourceBlackout.objects.create(
            resource=self.resource,
            start_time=start + timedelta(minutes=30),
            end_time=start + timedelta(hours=1, minutes=30),
            is_active=True,
            reason='Maintenance test',
            created_by=self.admin_user,
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(reverse('update_booking_status', args=[pending.id, 'approve']))

        self.assertEqual(response.status_code, 302)
        pending.refresh_from_db()
        self.assertEqual(pending.status, 'PENDING')

    def test_approve_booking_sends_qr_pdf_attachment_in_email(self):
        mail.outbox = []
        email_user = User.objects.create_user(
            username='requester_email',
            password='pass12345',
            email='requester@example.com',
            is_active=True,
        )
        start = timezone.now() + timedelta(days=1, hours=1)
        pending = Booking.objects.create(
            user=email_user,
            resource=self.resource,
            first_name='Req',
            last_name='Email',
            department='CSE',
            id_number='ID104',
            purpose='EVENT',
            purpose_description='Email approval test',
            title='Email approval test',
            start_time=start,
            end_time=start + timedelta(hours=2),
            status='PENDING',
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(reverse('update_booking_status', args=[pending.id, 'approve']))

        self.assertEqual(response.status_code, 302)
        self.assertGreaterEqual(len(mail.outbox), 1)
        sent_mail = mail.outbox[-1]
        self.assertIn('Booking Approved', sent_mail.subject)
        attachment_names = [attachment[0] for attachment in sent_mail.attachments if isinstance(attachment, tuple)]
        self.assertIn(f'booking-{pending.id}-qr-slip.pdf', attachment_names)

    def test_series_scope_approval_sends_single_email_for_recurring_group(self):
        mail.outbox = []
        email_user = User.objects.create_user(
            username='series_email_user',
            password='pass12345',
            email='series@example.com',
            is_active=True,
        )
        now = timezone.now() + timedelta(days=1)
        group_id = 'adminmailseries01'
        first = Booking.objects.create(
            user=email_user,
            resource=self.resource,
            first_name='Series',
            last_name='User',
            department='CSE',
            id_number='ID-SMAIL-1',
            purpose='CLASS',
            purpose_description='Series pending one',
            title='Series pending one',
            start_time=now,
            end_time=now + timedelta(hours=1),
            status='PENDING',
            recurrence_group=group_id,
            recurrence_pattern='DAILY',
            recurrence_index=1,
            recurrence_count=2,
        )
        second = Booking.objects.create(
            user=email_user,
            resource=self.resource,
            first_name='Series',
            last_name='User',
            department='CSE',
            id_number='ID-SMAIL-2',
            purpose='CLASS',
            purpose_description='Series pending two',
            title='Series pending two',
            start_time=now + timedelta(days=1),
            end_time=now + timedelta(days=1, hours=1),
            status='PENDING',
            recurrence_group=group_id,
            recurrence_pattern='DAILY',
            recurrence_index=2,
            recurrence_count=2,
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse('update_booking_status', args=[first.id, 'approve']),
            {'scope': 'series'},
        )

        self.assertEqual(response.status_code, 302)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, 'APPROVED')
        self.assertEqual(second.status, 'APPROVED')
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Recurring Booking Series Approved', mail.outbox[0].subject)

    def test_admin_approve_high_priority_moves_existing_approved_to_waitlist(self):
        now = timezone.now()
        low_priority_user = User.objects.create_user(
            username='low_priority_user',
            password='pass12345',
            is_active=True,
        )
        low_priority_booking = Booking.objects.create(
            user=low_priority_user,
            resource=self.resource,
            first_name='Low',
            last_name='Priority',
            department='CSE',
            id_number='ID-LP1',
            purpose='CLASS',
            purpose_description='Existing approved',
            title='Existing approved',
            start_time=now + timedelta(days=1, hours=9),
            end_time=now + timedelta(days=1, hours=11),
            status='APPROVED',
            priority_score=10,
        )
        high_priority_pending = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='High',
            last_name='Priority',
            department='CSE',
            id_number='ID-HP1',
            purpose='EXAM',
            purpose_description='Urgent exam slot',
            title='Urgent exam slot',
            start_time=low_priority_booking.start_time + timedelta(minutes=15),
            end_time=low_priority_booking.end_time - timedelta(minutes=15),
            status='PENDING',
            priority_score=95,
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(reverse('update_booking_status', args=[high_priority_pending.id, 'approve']))

        self.assertEqual(response.status_code, 302)
        low_priority_booking.refresh_from_db()
        high_priority_pending.refresh_from_db()
        self.assertEqual(low_priority_booking.status, 'WAITLIST')
        self.assertEqual(high_priority_pending.status, 'APPROVED')
        self.assertTrue(
            Notification.objects.filter(
                user=low_priority_user,
                message__contains='moved to waitlist',
            ).exists()
        )

    def test_checkin_scanner_hides_cancelled_and_shows_next_slot_per_resource(self):
        now = timezone.now()
        resource_b = Resource.objects.create(
            name='Seminar Hall B',
            resource_type='HALL',
            capacity=80,
            location='Block B',
            is_active=True,
        )
        cancelled = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='User',
            department='CSE',
            id_number='ID-CANCEL',
            purpose='EVENT',
            purpose_description='Cancelled slot',
            title='Cancelled slot',
            start_time=now + timedelta(hours=1),
            end_time=now + timedelta(hours=2),
            status='CANCELLED',
        )
        first_slot = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='User',
            department='CSE',
            id_number='ID-NEXT1',
            purpose='CLASS',
            purpose_description='First next slot',
            title='First next slot',
            start_time=now + timedelta(hours=2),
            end_time=now + timedelta(hours=3),
            status='APPROVED',
        )
        Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='User',
            department='CSE',
            id_number='ID-NEXT2',
            purpose='EVENT',
            purpose_description='Later slot',
            title='Later slot',
            start_time=now + timedelta(hours=4),
            end_time=now + timedelta(hours=5),
            status='APPROVED',
        )
        resource_b_waitlist = Booking.objects.create(
            user=self.request_user,
            resource=resource_b,
            first_name='Req',
            last_name='User',
            department='CSE',
            id_number='ID-B1',
            purpose='EVENT',
            purpose_description='Slot for resource B',
            title='Slot for resource B',
            start_time=now + timedelta(hours=3),
            end_time=now + timedelta(hours=4),
            status='WAITLIST',
        )
        pending = Booking.objects.create(
            user=self.request_user,
            resource=resource_b,
            first_name='Req',
            last_name='User',
            department='CSE',
            id_number='ID-BP',
            purpose='EVENT',
            purpose_description='Pending slot for resource B',
            title='Pending slot for resource B',
            start_time=now + timedelta(hours=5),
            end_time=now + timedelta(hours=6),
            status='PENDING',
        )
        resource_b_slot = Booking.objects.create(
            user=self.request_user,
            resource=resource_b,
            first_name='Req',
            last_name='User',
            department='CSE',
            id_number='ID-B2',
            purpose='CLASS',
            purpose_description='Approved slot for resource B',
            title='Approved slot for resource B',
            start_time=now + timedelta(hours=4),
            end_time=now + timedelta(hours=5),
            status='APPROVED',
        )
        self.client.force_login(self.admin_user)

        response = self.client.get(reverse('checkin_scanner'))

        self.assertEqual(response.status_code, 200)
        recent_ids = [booking.id for booking in response.context['recent_bookings']]
        self.assertNotIn(cancelled.id, recent_ids)
        self.assertNotIn(resource_b_waitlist.id, recent_ids)
        self.assertNotIn(pending.id, recent_ids)

        next_slots = response.context['next_resource_slots']
        slot_map = {slot['resource'].id: slot['booking'].id for slot in next_slots}
        self.assertEqual(slot_map.get(self.resource.id), first_slot.id)
        self.assertEqual(slot_map.get(resource_b.id), resource_b_slot.id)

    def test_checkin_scanner_data_returns_live_json_payload(self):
        now = timezone.now()
        Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Json',
            last_name='User',
            department='CSE',
            id_number='ID-JSON',
            purpose='CLASS',
            purpose_description='Live feed booking',
            title='Live feed booking',
            start_time=now + timedelta(minutes=10),
            end_time=now + timedelta(minutes=70),
            status='APPROVED',
        )
        self.client.force_login(self.admin_user)

        response = self.client.get(reverse('checkin_scanner_data'))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload['ok'])
        self.assertIn('next_resource_slots', payload)
        self.assertIn('recent_bookings', payload)
        self.assertIn('update_counts', payload)
        self.assertGreaterEqual(payload['next_slot_count'], 1)

    def test_checkin_scanner_shows_checkin_pending_countdown_for_unchecked_ongoing_slot(self):
        now = timezone.now()
        booking = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Pending',
            last_name='Checkin',
            department='CSE',
            id_number='ID-CHECKIN-PENDING',
            purpose='CLASS',
            purpose_description='Ongoing without check-in',
            title='Ongoing without check-in',
            start_time=now - timedelta(minutes=2),
            end_time=now + timedelta(minutes=58),
            status='APPROVED',
            checked_in_at=None,
        )
        self.client.force_login(self.admin_user)

        response = self.client.get(reverse('checkin_scanner'))

        self.assertEqual(response.status_code, 200)
        next_slots = response.context['next_resource_slots']
        target_slot = next((slot for slot in next_slots if slot['booking'].id == booking.id), None)
        self.assertIsNotNone(target_slot)
        self.assertIn('Check-in pending', target_slot['timing_label'])
        self.assertIn('NO_SHOW in', target_slot['timing_label'])

    def test_checkin_scanner_recent_bookings_places_completed_last(self):
        now = timezone.now()
        completed_booking = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Done',
            last_name='User',
            department='CSE',
            id_number='ID-DONE-1',
            purpose='CLASS',
            purpose_description='Completed booking',
            title='Completed booking',
            start_time=now - timedelta(hours=1),
            end_time=now - timedelta(minutes=5),
            status='COMPLETED',
            checked_in_at=now - timedelta(hours=1),
            checked_out_at=now - timedelta(minutes=3),
        )
        upcoming_booking = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Next',
            last_name='User',
            department='CSE',
            id_number='ID-NEXT-3',
            purpose='EVENT',
            purpose_description='Upcoming booking',
            title='Upcoming booking',
            start_time=now + timedelta(hours=2),
            end_time=now + timedelta(hours=3),
            status='APPROVED',
        )
        self.client.force_login(self.admin_user)

        response = self.client.get(reverse('checkin_scanner'))

        self.assertEqual(response.status_code, 200)
        recent_ids = [booking.id for booking in response.context['recent_bookings']]
        self.assertIn(completed_booking.id, recent_ids)
        self.assertIn(upcoming_booking.id, recent_ids)
        self.assertGreater(recent_ids.index(completed_booking.id), recent_ids.index(upcoming_booking.id))

    def test_manage_requests_orders_by_status_priority_then_priority_score(self):
        now = timezone.now()
        approved = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='Approved',
            department='CSE',
            id_number='ID-MAN-APP',
            purpose='CLASS',
            purpose_description='Approved booking',
            title='Approved booking',
            start_time=now + timedelta(hours=4),
            end_time=now + timedelta(hours=5),
            status='APPROVED',
            priority_score=99,
        )
        pending_low = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='PendingLow',
            department='CSE',
            id_number='ID-MAN-PL',
            purpose='CLASS',
            purpose_description='Pending low priority',
            title='Pending low priority',
            start_time=now + timedelta(hours=2),
            end_time=now + timedelta(hours=3),
            status='PENDING',
            priority_score=10,
        )
        pending_high = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='PendingHigh',
            department='CSE',
            id_number='ID-MAN-PH',
            purpose='CLASS',
            purpose_description='Pending high priority',
            title='Pending high priority',
            start_time=now + timedelta(hours=3),
            end_time=now + timedelta(hours=4),
            status='PENDING',
            priority_score=80,
        )
        waitlist = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='Waitlist',
            department='CSE',
            id_number='ID-MAN-WL',
            purpose='EVENT',
            purpose_description='Waitlisted booking',
            title='Waitlisted booking',
            start_time=now + timedelta(hours=1),
            end_time=now + timedelta(hours=2),
            status='WAITLIST',
            priority_score=50,
        )
        no_show = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='NoShow',
            department='CSE',
            id_number='ID-MAN-NS',
            purpose='EVENT',
            purpose_description='No show booking',
            title='No show booking',
            start_time=now - timedelta(hours=2),
            end_time=now - timedelta(hours=1),
            status='NO_SHOW',
            priority_score=100,
            no_show_marked=True,
        )
        self.client.force_login(self.admin_user)

        response = self.client.get(reverse('manage_requests'))

        self.assertEqual(response.status_code, 200)
        ordered_ids = [booking.id for booking in response.context['bookings']]
        self.assertEqual(
            ordered_ids,
            [pending_high.id, pending_low.id, waitlist.id, approved.id, no_show.id],
        )

    def test_manage_requests_groups_recurring_series_as_single_row(self):
        now = timezone.now()
        series_group = 'adminseries01'
        first = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='Series',
            department='CSE',
            id_number='ID-MAN-S1',
            purpose='CLASS',
            purpose_description='Series occurrence 1',
            title='Series occurrence 1',
            start_time=now + timedelta(days=1),
            end_time=now + timedelta(days=1, hours=1),
            status='PENDING',
            recurrence_group=series_group,
            recurrence_pattern='DAILY',
            recurrence_index=1,
            recurrence_count=2,
        )
        Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='Series',
            department='CSE',
            id_number='ID-MAN-S2',
            purpose='CLASS',
            purpose_description='Series occurrence 2',
            title='Series occurrence 2',
            start_time=now + timedelta(days=2),
            end_time=now + timedelta(days=2, hours=1),
            status='PENDING',
            recurrence_group=series_group,
            recurrence_pattern='DAILY',
            recurrence_index=2,
            recurrence_count=2,
        )
        self.client.force_login(self.admin_user)

        response = self.client.get(reverse('manage_requests'))

        self.assertEqual(response.status_code, 200)
        request_rows = response.context['request_rows']
        series_rows = [row for row in request_rows if row['is_series'] and row['group'] == series_group]
        self.assertEqual(len(series_rows), 1)
        self.assertEqual(series_rows[0]['occurrence_count'], 2)
        self.assertEqual(series_rows[0]['booking'].id, first.id)

    def test_update_booking_status_series_scope_approves_all_pending_occurrences(self):
        now = timezone.now()
        series_group = 'adminseries02'
        first = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='Series',
            department='CSE',
            id_number='ID-MAN-A1',
            purpose='CLASS',
            purpose_description='Series approve 1',
            title='Series approve 1',
            start_time=now + timedelta(days=1),
            end_time=now + timedelta(days=1, hours=1),
            status='PENDING',
            recurrence_group=series_group,
            recurrence_pattern='DAILY',
            recurrence_index=1,
            recurrence_count=2,
        )
        second = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='Series',
            department='CSE',
            id_number='ID-MAN-A2',
            purpose='CLASS',
            purpose_description='Series approve 2',
            title='Series approve 2',
            start_time=now + timedelta(days=2),
            end_time=now + timedelta(days=2, hours=1),
            status='WAITLIST',
            recurrence_group=series_group,
            recurrence_pattern='DAILY',
            recurrence_index=2,
            recurrence_count=2,
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse('update_booking_status', args=[first.id, 'approve']),
            {'scope': 'series'},
        )

        self.assertEqual(response.status_code, 302)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, 'APPROVED')
        self.assertEqual(second.status, 'APPROVED')

    def test_manage_requests_series_row_contains_dropdown_occurrences(self):
        now = timezone.now()
        series_group = 'adminseriesdrop01'
        Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='Series',
            department='CSE',
            id_number='ID-MAN-D1',
            purpose='CLASS',
            purpose_description='Series dropdown 1',
            title='Series dropdown 1',
            start_time=now + timedelta(days=1),
            end_time=now + timedelta(days=1, hours=1),
            status='APPROVED',
            recurrence_group=series_group,
            recurrence_pattern='DAILY',
            recurrence_index=1,
            recurrence_count=2,
        )
        Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='Series',
            department='CSE',
            id_number='ID-MAN-D2',
            purpose='CLASS',
            purpose_description='Series dropdown 2',
            title='Series dropdown 2',
            start_time=now + timedelta(days=2),
            end_time=now + timedelta(days=2, hours=1),
            status='PENDING',
            recurrence_group=series_group,
            recurrence_pattern='DAILY',
            recurrence_index=2,
            recurrence_count=2,
        )
        self.client.force_login(self.admin_user)

        response = self.client.get(reverse('manage_requests'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'View Slots')
        self.assertContains(response, 'Cancel Full Series')
        request_rows = response.context['request_rows']
        series_row = next(row for row in request_rows if row['is_series'] and row['group'] == series_group)
        self.assertEqual(len(series_row['occurrences']), 2)
        self.assertTrue(series_row['can_cancel_series'])

    def test_admin_can_cancel_full_recurring_series(self):
        now = timezone.now()
        series_group = 'adminseriescancel01'
        first = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='Series',
            department='CSE',
            id_number='ID-MAN-C1',
            purpose='CLASS',
            purpose_description='Series cancel 1',
            title='Series cancel 1',
            start_time=now + timedelta(days=1),
            end_time=now + timedelta(days=1, hours=1),
            status='APPROVED',
            recurrence_group=series_group,
            recurrence_pattern='DAILY',
            recurrence_index=1,
            recurrence_count=2,
        )
        second = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='Series',
            department='CSE',
            id_number='ID-MAN-C2',
            purpose='CLASS',
            purpose_description='Series cancel 2',
            title='Series cancel 2',
            start_time=now + timedelta(days=2),
            end_time=now + timedelta(days=2, hours=1),
            status='WAITLIST',
            recurrence_group=series_group,
            recurrence_pattern='DAILY',
            recurrence_index=2,
            recurrence_count=2,
        )
        waitlisted = Booking.objects.create(
            user=self.request_user,
            resource=self.resource,
            first_name='Req',
            last_name='Series',
            department='CSE',
            id_number='ID-MAN-C3',
            purpose='EVENT',
            purpose_description='Should promote after full cancel',
            title='Should promote after full cancel',
            start_time=first.start_time + timedelta(minutes=10),
            end_time=first.end_time + timedelta(minutes=10),
            status='WAITLIST',
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse('cancel_booking_series_admin', args=[series_group]),
            {'reason': 'Maintenance block'},
        )

        self.assertEqual(response.status_code, 302)
        first.refresh_from_db()
        second.refresh_from_db()
        waitlisted.refresh_from_db()
        self.assertEqual(first.status, 'CANCELLED')
        self.assertEqual(second.status, 'CANCELLED')
        self.assertEqual(waitlisted.status, 'APPROVED')


class NotificationActionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='u1', password='pass12345', is_active=True)
        self.client.force_login(self.user)

    def test_clear_notifications_requires_post(self):
        response = self.client.get(reverse('clear_notifications'))
        self.assertEqual(response.status_code, 405)

    def test_clear_notifications_marks_unread_as_read(self):
        Notification.objects.create(user=self.user, message='n1', is_read=False)
        Notification.objects.create(user=self.user, message='n2', is_read=False)

        response = self.client.post(reverse('clear_notifications'))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Notification.objects.filter(user=self.user, is_read=False).count(), 0)


class BookingEnhancementFlowTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_user(
            username='admin2',
            password='pass12345',
            is_staff=True,
            is_superuser=True,
            is_active=True,
        )
        self.user = User.objects.create_user(username='normal1', password='pass12345', is_active=True)
        self.resource = Resource.objects.create(
            name='Lab 01',
            resource_type='LAB',
            capacity=40,
            location='Block B',
            is_active=True,
        )
        self.department = Department.objects.create(
            code='CSE',
            name='Computer Science and Engineering',
            total_semesters=6,
            is_active=True,
        )
        self.semester = self.department.semesters.get(number=1)

    def test_booking_form_shows_repeat_pattern_choices(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('book_resource', args=[self.resource.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="id_recurrence_pattern"')
        self.assertContains(response, '>Does not repeat<')
        self.assertContains(response, '>Daily<')
        self.assertContains(response, '>Weekly<')

    def test_recurring_booking_creates_multiple_entries(self):
        self.client.force_login(self.user)
        start = timezone.now() + timedelta(days=1)
        end = start + timedelta(hours=1)
        payload = {
            'first_name': 'A',
            'last_name': 'User',
            'department': str(self.department.id),
            'semester': str(self.semester.id),
            'id_number': 'ID-R1',
            'start_time': start.strftime('%Y-%m-%d %H:%M'),
            'end_time': end.strftime('%Y-%m-%d %H:%M'),
            'purpose': 'CLASS',
            'purpose_description': 'Recurring practical',
            'is_recurring': 'on',
            'recurrence_pattern': 'DAILY',
            'recurrence_count': '3',
            'join_waitlist_if_conflict': 'on',
        }

        response = self.client.post(reverse('book_resource', args=[self.resource.id]), payload)

        self.assertEqual(response.status_code, 302)
        created = Booking.objects.filter(user=self.user, resource=self.resource)
        self.assertEqual(created.count(), 3)
        self.assertTrue(all(item.recurrence_pattern == 'DAILY' for item in created))

    def test_recurring_submission_sends_single_confirmation_email(self):
        mail.outbox = []
        email_user = User.objects.create_user(
            username='recurring_mail_user',
            password='pass12345',
            email='recurring.mail@example.com',
            is_active=True,
        )
        self.client.force_login(email_user)
        start = timezone.now() + timedelta(days=1)
        end = start + timedelta(hours=1)
        payload = {
            'first_name': 'Mail',
            'last_name': 'User',
            'department': str(self.department.id),
            'semester': str(self.semester.id),
            'id_number': 'ID-RMAIL-1',
            'start_time': start.strftime('%Y-%m-%d %H:%M'),
            'end_time': end.strftime('%Y-%m-%d %H:%M'),
            'purpose': 'CLASS',
            'purpose_description': 'Recurring mail check',
            'is_recurring': 'on',
            'recurrence_pattern': 'DAILY',
            'recurrence_count': '3',
            'join_waitlist_if_conflict': 'on',
        }

        response = self.client.post(reverse('book_resource', args=[self.resource.id]), payload)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Recurring Booking Confirmation', mail.outbox[0].subject)

    def test_booking_history_displays_repeat_pattern_for_recurring_booking(self):
        self.client.force_login(self.user)
        base = timezone.now() + timedelta(days=1, hours=2)
        series_group = 'histpattern01'
        for idx in range(2):
            start = base + timedelta(days=idx)
            Booking.objects.create(
                user=self.user,
                resource=self.resource,
                first_name='A',
                last_name='User',
                department='CSE',
                id_number=f'ID-HIST-{idx}',
                purpose='CLASS',
                purpose_description='Recurring history display',
                title='Recurring history display',
                start_time=start,
                end_time=start + timedelta(hours=1),
                status='APPROVED',
                recurrence_group=series_group,
                recurrence_pattern='DAILY',
                recurrence_index=idx + 1,
                recurrence_count=2,
            )

        response = self.client.get(reverse('booking_history'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Repeat Pattern:')

    def test_booking_form_preloads_profile_department_semester(self):
        Profile.objects.create(
            user=self.user,
            role='STUDENT',
            id_number='STU-BOOK-1',
            department=self.department.code,
            semester='S2',
            phone_number='1234567890',
            gender='M',
        )

        self.client.force_login(self.user)
        response = self.client.get(reverse('book_resource', args=[self.resource.id]))

        self.assertEqual(response.status_code, 200)
        form = response.context['form']
        self.assertEqual(form.initial.get('department'), self.department.id)
        self.assertTrue(form.fields['semester'].queryset.exists())
        self.assertEqual(form.initial.get('semester'), self.department.semesters.get(number=2).id)
        self.assertContains(response, 'Daily')

    def test_booking_history_collapses_recurring_series_to_single_card(self):
        self.client.force_login(self.user)
        base = timezone.now() + timedelta(days=2)
        series_group = 'histcollapse01'
        for idx in range(3):
            start = base + timedelta(days=idx)
            Booking.objects.create(
                user=self.user,
                resource=self.resource,
                first_name='A',
                last_name='User',
                department='CSE',
                id_number=f'ID-HCOL-{idx}',
                purpose='CLASS',
                purpose_description='Recurring collapse display',
                title='Recurring collapse display',
                start_time=start,
                end_time=start + timedelta(hours=1),
                status='APPROVED',
                recurrence_group=series_group,
                recurrence_pattern='DAILY',
                recurrence_index=idx + 1,
                recurrence_count=3,
            )

        response = self.client.get(reverse('booking_history'))

        self.assertEqual(response.status_code, 200)
        history_cards = response.context['history_cards']
        series_cards = [item for item in history_cards if item['kind'] == 'series' and item['group'] == series_group]
        self.assertEqual(len(series_cards), 1)
        self.assertEqual(series_cards[0]['occurrence_count'], 3)

    def test_recurring_series_page_shows_one_by_one_cancel_modal(self):
        self.client.force_login(self.user)
        base = timezone.now() + timedelta(days=1, hours=2)
        series_group = 'recmodal01'
        first = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='A',
            last_name='User',
            department='CSE',
            id_number='ID-RMOD-1',
            purpose='CLASS',
            purpose_description='Recurring modal display',
            title='Recurring modal display',
            start_time=base,
            end_time=base + timedelta(hours=1),
            status='APPROVED',
            recurrence_group=series_group,
            recurrence_pattern='DAILY',
            recurrence_index=1,
            recurrence_count=2,
        )
        Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='A',
            last_name='User',
            department='CSE',
            id_number='ID-RMOD-2',
            purpose='CLASS',
            purpose_description='Recurring modal display',
            title='Recurring modal display',
            start_time=base + timedelta(days=1),
            end_time=base + timedelta(days=1, hours=1),
            status='APPROVED',
            recurrence_group=series_group,
            recurrence_pattern='DAILY',
            recurrence_index=2,
            recurrence_count=2,
        )

        response = self.client.get(reverse('recurring_series'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="cancelOccurrenceModal"')
        self.assertContains(response, reverse('cancel_recurrence_occurrence', args=[first.id]))

    def test_recurring_series_hides_manage_buttons_when_all_slots_cancelled(self):
        self.client.force_login(self.user)
        base = timezone.now() + timedelta(days=1, hours=1)
        series_group = 'recallcancel01'
        for idx in range(2):
            Booking.objects.create(
                user=self.user,
                resource=self.resource,
                first_name='A',
                last_name='User',
                department='CSE',
                id_number=f'ID-RALL-{idx}',
                purpose='CLASS',
                purpose_description='All cancelled series',
                title='All cancelled series',
                start_time=base + timedelta(days=idx),
                end_time=base + timedelta(days=idx, hours=1),
                status='CANCELLED',
                recurrence_group=series_group,
                recurrence_pattern='DAILY',
                recurrence_index=idx + 1,
                recurrence_count=2,
            )

        response = self.client.get(reverse('recurring_series'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No active slots to manage.')
        self.assertNotContains(response, 'Cancel All Upcoming')
        self.assertNotContains(response, 'Pause')
        self.assertNotContains(response, 'Resume')

    def test_cancel_booking_promotes_waitlisted(self):
        now = timezone.now() + timedelta(days=1)
        approved = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='A',
            last_name='User',
            department='CSE',
            id_number='ID-A1',
            purpose='CLASS',
            purpose_description='Approved slot',
            title='Approved slot',
            start_time=now,
            end_time=now + timedelta(hours=2),
            status='APPROVED',
        )
        waitlisted = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='A',
            last_name='User',
            department='CSE',
            id_number='ID-W1',
            purpose='EVENT',
            purpose_description='Waitlisted slot',
            title='Waitlisted slot',
            start_time=now + timedelta(minutes=30),
            end_time=now + timedelta(hours=1, minutes=30),
            status='WAITLIST',
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse('cancel_booking', args=[approved.id]),
            {'reason': 'Emergency maintenance'}
        )

        self.assertEqual(response.status_code, 302)
        approved.refresh_from_db()
        waitlisted.refresh_from_db()
        self.assertEqual(approved.status, 'CANCELLED')
        self.assertEqual(waitlisted.status, 'APPROVED')

    def test_reject_user_marks_deleted(self):
        pending = User.objects.create_user(username='pending1', password='pass12345', is_active=False)
        Profile.objects.create(
            user=pending,
            role='STUDENT',
            id_number='ID-P1',
            department='CSE',
        )
        now = timezone.now() + timedelta(days=1)
        approved = Booking.objects.create(
            user=pending,
            resource=self.resource,
            first_name='Pending',
            last_name='User',
            department='CSE',
            id_number='ID-P1',
            purpose='CLASS',
            purpose_description='Approved booking before delete',
            title='Approved booking before delete',
            start_time=now,
            end_time=now + timedelta(hours=2),
            status='APPROVED',
        )
        waitlisted = Booking.objects.create(
            user=pending,
            resource=self.resource,
            first_name='Pending',
            last_name='User',
            department='CSE',
            id_number='ID-P1',
            purpose='EVENT',
            purpose_description='Waitlist booking before delete',
            title='Waitlist booking before delete',
            start_time=now + timedelta(minutes=20),
            end_time=now + timedelta(hours=1, minutes=40),
            status='WAITLIST',
        )
        pending_status = Booking.objects.create(
            user=pending,
            resource=self.resource,
            first_name='Pending',
            last_name='User',
            department='CSE',
            id_number='ID-P1',
            purpose='EVENT',
            purpose_description='Pending booking before delete',
            title='Pending booking before delete',
            start_time=now + timedelta(hours=3),
            end_time=now + timedelta(hours=4),
            status='PENDING',
        )
        waitlist_user = User.objects.create_user(
            username='reject_wait_user',
            password='pass12345',
            is_active=True,
        )
        promoted_candidate = Booking.objects.create(
            user=waitlist_user,
            resource=self.resource,
            first_name='Wait',
            last_name='User',
            department='CSE',
            id_number='ID-RW1',
            purpose='EVENT',
            purpose_description='Should promote after delete cancellation',
            title='Should promote after delete cancellation',
            start_time=now + timedelta(minutes=15),
            end_time=now + timedelta(hours=1, minutes=45),
            status='WAITLIST',
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(reverse('reject_user', args=[pending.id]))

        self.assertEqual(response.status_code, 302)
        pending.refresh_from_db()
        pending.profile.refresh_from_db()
        approved.refresh_from_db()
        waitlisted.refresh_from_db()
        pending_status.refresh_from_db()
        promoted_candidate.refresh_from_db()
        self.assertFalse(pending.is_active)
        self.assertTrue(pending.profile.is_deleted)
        self.assertEqual(approved.status, 'CANCELLED')
        self.assertEqual(waitlisted.status, 'CANCELLED')
        self.assertEqual(pending_status.status, 'CANCELLED')
        self.assertEqual(promoted_candidate.status, 'APPROVED')

    def test_ban_user_cancels_active_bookings(self):
        target = User.objects.create_user(username='ban_target', password='pass12345', is_active=True)
        Profile.objects.create(
            user=target,
            role='STUDENT',
            id_number='ID-BAN1',
            department='CSE',
        )
        now = timezone.now() + timedelta(days=1)
        approved = Booking.objects.create(
            user=target,
            resource=self.resource,
            first_name='Ban',
            last_name='Target',
            department='CSE',
            id_number='ID-BAN1',
            purpose='CLASS',
            purpose_description='Approved booking before ban',
            title='Approved booking before ban',
            start_time=now,
            end_time=now + timedelta(hours=2),
            status='APPROVED',
        )
        pending_status = Booking.objects.create(
            user=target,
            resource=self.resource,
            first_name='Ban',
            last_name='Target',
            department='CSE',
            id_number='ID-BAN1',
            purpose='EVENT',
            purpose_description='Pending booking before ban',
            title='Pending booking before ban',
            start_time=now + timedelta(hours=3),
            end_time=now + timedelta(hours=4),
            status='PENDING',
        )
        waitlist_user = User.objects.create_user(
            username='ban_wait_user',
            password='pass12345',
            is_active=True,
        )
        promoted_candidate = Booking.objects.create(
            user=waitlist_user,
            resource=self.resource,
            first_name='Wait',
            last_name='User',
            department='CSE',
            id_number='ID-BW1',
            purpose='EVENT',
            purpose_description='Should promote after ban cancellation',
            title='Should promote after ban cancellation',
            start_time=now + timedelta(minutes=10),
            end_time=now + timedelta(hours=1, minutes=50),
            status='WAITLIST',
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(reverse('ban_user', args=[target.id]))

        self.assertEqual(response.status_code, 302)
        target.refresh_from_db()
        target.profile.refresh_from_db()
        approved.refresh_from_db()
        pending_status.refresh_from_db()
        promoted_candidate.refresh_from_db()
        self.assertFalse(target.is_active)
        self.assertTrue(target.profile.is_banned)
        self.assertFalse(target.profile.is_deleted)
        self.assertEqual(approved.status, 'CANCELLED')
        self.assertEqual(pending_status.status, 'CANCELLED')
        self.assertEqual(promoted_candidate.status, 'APPROVED')

    def test_user_cancel_approved_booking_promotes_waitlisted(self):
        now = timezone.now() + timedelta(days=1)
        approved = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='A',
            last_name='User',
            department='CSE',
            id_number='ID-C1',
            purpose='CLASS',
            purpose_description='Approved slot',
            title='Approved slot',
            start_time=now,
            end_time=now + timedelta(hours=2),
            status='APPROVED',
        )
        waitlist_user = User.objects.create_user(
            username='wait_user',
            password='pass12345',
            is_active=True,
        )
        waitlisted = Booking.objects.create(
            user=waitlist_user,
            resource=self.resource,
            first_name='Wait',
            last_name='User',
            department='CSE',
            id_number='ID-WC1',
            purpose='EVENT',
            purpose_description='Waitlisted slot',
            title='Waitlisted slot',
            start_time=now + timedelta(minutes=20),
            end_time=now + timedelta(hours=1, minutes=40),
            status='WAITLIST',
        )
        self.client.force_login(self.user)

        response = self.client.post(reverse('cancel_user_booking', args=[approved.id]))

        self.assertEqual(response.status_code, 302)
        approved.refresh_from_db()
        waitlisted.refresh_from_db()
        self.assertEqual(approved.status, 'CANCELLED')
        self.assertEqual(waitlisted.status, 'APPROVED')

    def test_blackout_creation_moves_approved_to_waitlist_and_suggests_next_slot(self):
        self.resource.available_from = time(9, 0)
        self.resource.available_to = time(18, 0)
        self.resource.save(update_fields=['available_from', 'available_to'])

        target_date = timezone.localdate() + timedelta(days=2)
        approved_start = timezone.make_aware(datetime.combine(target_date, time(10, 0)))
        approved_end = timezone.make_aware(datetime.combine(target_date, time(12, 0)))
        waitlist_start = timezone.make_aware(datetime.combine(target_date, time(10, 30)))
        waitlist_end = timezone.make_aware(datetime.combine(target_date, time(12, 30)))
        approved = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Main',
            last_name='Approved',
            department='CSE',
            id_number='ID-MB1',
            purpose='CLASS',
            purpose_description='Approved booking',
            title='Approved booking',
            start_time=approved_start,
            end_time=approved_end,
            status='APPROVED',
        )
        waitlisted = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Main',
            last_name='Wait',
            department='CSE',
            id_number='ID-MB2',
            purpose='EVENT',
            purpose_description='Waitlisted booking',
            title='Waitlisted booking',
            start_time=waitlist_start,
            end_time=waitlist_end,
            status='WAITLIST',
        )
        self.client.force_login(self.admin_user)

        blackout_start = timezone.make_aware(datetime.combine(target_date, time(9, 30)))
        blackout_end = timezone.make_aware(datetime.combine(target_date, time(12, 30)))
        response = self.client.post(
            reverse('manage_blackouts'),
            {
                'resource': str(self.resource.id),
                'start_time': blackout_start.strftime('%Y-%m-%dT%H:%M'),
                'end_time': blackout_end.strftime('%Y-%m-%dT%H:%M'),
                'reason': 'Maintenance upgrade',
                'is_active': 'on',
            },
        )

        self.assertEqual(response.status_code, 302)
        approved.refresh_from_db()
        waitlisted.refresh_from_db()
        self.assertEqual(approved.status, 'WAITLIST')
        self.assertEqual(approved.maintenance_reschedule_status, 'PENDING')
        self.assertIsNotNone(approved.maintenance_suggested_start_time)
        self.assertEqual(waitlisted.status, 'WAITLIST')
        self.assertEqual(waitlisted.maintenance_reschedule_status, 'PENDING')
        self.assertIsNotNone(waitlisted.maintenance_suggested_start_time)

    def test_user_can_accept_maintenance_suggested_reschedule(self):
        target_date = timezone.localdate() + timedelta(days=3)
        suggested_start = timezone.make_aware(datetime.combine(target_date, time(14, 0)))
        suggested_end = timezone.make_aware(datetime.combine(target_date, time(16, 0)))
        booking = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Accept',
            last_name='User',
            department='CSE',
            id_number='ID-MA1',
            purpose='CLASS',
            purpose_description='Maintenance accept test',
            title='Maintenance accept test',
            start_time=timezone.make_aware(datetime.combine(target_date, time(10, 0))),
            end_time=timezone.make_aware(datetime.combine(target_date, time(12, 0))),
            status='WAITLIST',
            paused_previous_status='APPROVED',
            maintenance_reschedule_status='PENDING',
            maintenance_original_start_time=timezone.make_aware(datetime.combine(target_date, time(10, 0))),
            maintenance_original_end_time=timezone.make_aware(datetime.combine(target_date, time(12, 0))),
            maintenance_suggested_start_time=suggested_start,
            maintenance_suggested_end_time=suggested_end,
        )
        self.client.force_login(self.user)

        response = self.client.post(reverse('accept_maintenance_reschedule', args=[booking.id]))

        self.assertEqual(response.status_code, 302)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'APPROVED')
        self.assertEqual(booking.maintenance_reschedule_status, 'ACCEPTED')
        self.assertEqual(
            timezone.localtime(booking.start_time).strftime('%Y-%m-%d %H:%M'),
            suggested_start.strftime('%Y-%m-%d %H:%M'),
        )

    def test_user_decline_maintenance_suggested_reschedule_cancels_booking(self):
        target_date = timezone.localdate() + timedelta(days=3)
        booking = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Decline',
            last_name='User',
            department='CSE',
            id_number='ID-MD1',
            purpose='EVENT',
            purpose_description='Maintenance decline test',
            title='Maintenance decline test',
            start_time=timezone.make_aware(datetime.combine(target_date, time(10, 0))),
            end_time=timezone.make_aware(datetime.combine(target_date, time(12, 0))),
            status='WAITLIST',
            maintenance_reschedule_status='PENDING',
            maintenance_original_start_time=timezone.make_aware(datetime.combine(target_date, time(10, 0))),
            maintenance_original_end_time=timezone.make_aware(datetime.combine(target_date, time(12, 0))),
            maintenance_suggested_start_time=timezone.make_aware(datetime.combine(target_date, time(14, 0))),
            maintenance_suggested_end_time=timezone.make_aware(datetime.combine(target_date, time(16, 0))),
        )
        self.client.force_login(self.user)

        response = self.client.post(reverse('decline_maintenance_reschedule', args=[booking.id]))

        self.assertEqual(response.status_code, 302)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'CANCELLED')
        self.assertEqual(booking.maintenance_reschedule_status, 'DECLINED')

    def test_waitlist_promotion_skips_slot_blocked_by_blackout(self):
        target_date = timezone.localdate() + timedelta(days=4)
        waitlisted = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Blocked',
            last_name='Wait',
            department='CSE',
            id_number='ID-MP1',
            purpose='CLASS',
            purpose_description='Blocked by blackout',
            title='Blocked by blackout',
            start_time=timezone.make_aware(datetime.combine(target_date, time(11, 0))),
            end_time=timezone.make_aware(datetime.combine(target_date, time(13, 0))),
            status='WAITLIST',
        )
        ResourceBlackout.objects.create(
            resource=self.resource,
            start_time=timezone.make_aware(datetime.combine(target_date, time(10, 30))),
            end_time=timezone.make_aware(datetime.combine(target_date, time(13, 30))),
            is_active=True,
            reason='Blackout blocks promotion',
            created_by=self.admin_user,
        )

        promoted = promote_waitlisted_booking(self.resource)

        self.assertIsNone(promoted)
        waitlisted.refresh_from_db()
        self.assertEqual(waitlisted.status, 'WAITLIST')

    def test_waitlisted_booking_can_be_rescheduled(self):
        target_date = timezone.localdate() + timedelta(days=2)
        initial_start = timezone.make_aware(datetime.combine(target_date, time(9, 0)))
        initial_end = timezone.make_aware(datetime.combine(target_date, time(10, 0)))
        waitlisted = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='A',
            last_name='User',
            department='CSE',
            id_number='ID-RS1',
            purpose='CLASS',
            purpose_description='Initial waitlisted slot',
            title='Initial waitlisted slot',
            start_time=initial_start,
            end_time=initial_end,
            status='WAITLIST',
        )
        self.client.force_login(self.user)

        new_start = timezone.make_aware(datetime.combine(target_date, time(11, 0)))
        new_end = timezone.make_aware(datetime.combine(target_date, time(12, 0)))
        response = self.client.post(
            reverse('edit_booking', args=[waitlisted.id]),
            {
                'start_time': new_start.strftime('%Y-%m-%d %H:%M'),
                'end_time': new_end.strftime('%Y-%m-%d %H:%M'),
                'purpose': 'CLASS',
                'purpose_description': 'Rescheduled by user',
                'join_waitlist_if_conflict': 'on',
            },
        )

        self.assertEqual(response.status_code, 302)
        waitlisted.refresh_from_db()
        self.assertEqual(
            timezone.localtime(waitlisted.start_time).strftime('%Y-%m-%d %H:%M'),
            new_start.strftime('%Y-%m-%d %H:%M'),
        )
        self.assertEqual(
            timezone.localtime(waitlisted.end_time).strftime('%Y-%m-%d %H:%M'),
            new_end.strftime('%Y-%m-%d %H:%M'),
        )
        self.assertIn(waitlisted.status, {'APPROVED', 'PENDING', 'WAITLIST'})

    def test_waitlisted_booking_with_past_original_start_can_still_be_rescheduled(self):
        past_date = timezone.localdate() - timedelta(days=1)
        past_start = timezone.make_aware(datetime.combine(past_date, time(9, 0)))
        past_end = timezone.make_aware(datetime.combine(past_date, time(10, 0)))
        waitlisted = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Past',
            last_name='Wait',
            department='CSE',
            id_number='ID-RS2',
            purpose='CLASS',
            purpose_description='Old waitlisted slot',
            title='Old waitlisted slot',
            start_time=past_start,
            end_time=past_end,
            status='WAITLIST',
        )
        self.client.force_login(self.user)

        edit_page = self.client.get(reverse('edit_booking', args=[waitlisted.id]))
        self.assertEqual(edit_page.status_code, 200)

        target_date = timezone.localdate() + timedelta(days=2)
        new_start = timezone.make_aware(datetime.combine(target_date, time(11, 0)))
        new_end = timezone.make_aware(datetime.combine(target_date, time(12, 0)))
        response = self.client.post(
            reverse('edit_booking', args=[waitlisted.id]),
            {
                'start_time': new_start.strftime('%Y-%m-%d %H:%M'),
                'end_time': new_end.strftime('%Y-%m-%d %H:%M'),
                'purpose': 'CLASS',
                'purpose_description': 'Moved from past waitlist slot',
                'join_waitlist_if_conflict': 'on',
            },
        )

        self.assertEqual(response.status_code, 302)
        waitlisted.refresh_from_db()
        self.assertEqual(
            timezone.localtime(waitlisted.start_time).strftime('%Y-%m-%d %H:%M'),
            new_start.strftime('%Y-%m-%d %H:%M'),
        )

    def test_resource_availability_endpoint_returns_free_and_waitlist_slots(self):
        self.resource.available_from = time(9, 0)
        self.resource.available_to = time(12, 0)
        self.resource.save(update_fields=['available_from', 'available_to'])

        target_date = timezone.localdate() + timedelta(days=2)
        approved_start = timezone.make_aware(datetime.combine(target_date, time(10, 0)))
        approved_end = timezone.make_aware(datetime.combine(target_date, time(11, 0)))
        waitlist_start = timezone.make_aware(datetime.combine(target_date, time(11, 0)))
        waitlist_end = timezone.make_aware(datetime.combine(target_date, time(11, 30)))

        Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Book',
            last_name='One',
            department='CSE',
            id_number='ID-AV1',
            purpose='CLASS',
            purpose_description='Approved slot',
            title='Approved slot',
            start_time=approved_start,
            end_time=approved_end,
            status='APPROVED',
        )
        Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Wait',
            last_name='One',
            department='CSE',
            id_number='ID-AV2',
            purpose='EVENT',
            purpose_description='Waitlist slot',
            title='Waitlist slot',
            start_time=waitlist_start,
            end_time=waitlist_end,
            status='WAITLIST',
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('resource_availability', args=[self.resource.id]),
            {'date': target_date.strftime('%Y-%m-%d')},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        free_labels = {item['label'] for item in payload['free_periods']}
        self.assertIn('09:00 - 10:00', free_labels)
        self.assertIn('11:00 - 12:00', free_labels)
        self.assertEqual(len(payload['waitlist_slots']), 1)
        self.assertEqual(payload['waitlist_slots'][0]['status'], 'WAITLIST')

    def test_bookings_feed_excludes_cancelled_and_no_show(self):
        current = timezone.now() + timedelta(days=1)
        approved = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Feed',
            last_name='Approved',
            department='CSE',
            id_number='ID-F1',
            purpose='CLASS',
            purpose_description='Approved feed slot',
            title='Approved feed slot',
            start_time=current.replace(hour=9, minute=0, second=0, microsecond=0),
            end_time=current.replace(hour=10, minute=0, second=0, microsecond=0),
            status='APPROVED',
        )
        cancelled = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Feed',
            last_name='Cancelled',
            department='CSE',
            id_number='ID-F2',
            purpose='EVENT',
            purpose_description='Cancelled feed slot',
            title='Cancelled feed slot',
            start_time=current.replace(hour=10, minute=0, second=0, microsecond=0),
            end_time=current.replace(hour=11, minute=0, second=0, microsecond=0),
            status='CANCELLED',
        )
        no_show = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Feed',
            last_name='NoShow',
            department='CSE',
            id_number='ID-F3',
            purpose='EVENT',
            purpose_description='No show feed slot',
            title='No show feed slot',
            start_time=current.replace(hour=11, minute=0, second=0, microsecond=0),
            end_time=current.replace(hour=12, minute=0, second=0, microsecond=0),
            status='NO_SHOW',
        )
        denied = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Feed',
            last_name='Denied',
            department='CSE',
            id_number='ID-F4',
            purpose='EVENT',
            purpose_description='Denied feed slot',
            title='Denied feed slot',
            start_time=current.replace(hour=12, minute=0, second=0, microsecond=0),
            end_time=current.replace(hour=13, minute=0, second=0, microsecond=0),
            status='DENIED',
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse('bookings_feed'))

        self.assertEqual(response.status_code, 200)
        event_ids = {event['id'] for event in response.json()}
        self.assertIn(approved.id, event_ids)
        self.assertNotIn(cancelled.id, event_ids)
        self.assertNotIn(no_show.id, event_ids)
        self.assertNotIn(denied.id, event_ids)

    def test_bookings_feed_includes_active_maintenance_events(self):
        target_date = timezone.localdate() + timedelta(days=2)
        blackout = ResourceBlackout.objects.create(
            resource=self.resource,
            start_time=timezone.make_aware(datetime.combine(target_date, time(9, 0))),
            end_time=timezone.make_aware(datetime.combine(target_date, time(11, 0))),
            is_active=True,
            reason='Electrical maintenance',
            created_by=self.admin_user,
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse('bookings_feed'))

        self.assertEqual(response.status_code, 200)
        blackout_event = next(
            (event for event in response.json() if str(event.get('id')) == f'blackout-{blackout.id}'),
            None,
        )
        self.assertIsNotNone(blackout_event)
        self.assertEqual(blackout_event['extendedProps']['status'], 'MAINTENANCE')

    def test_calendar_day_details_includes_booked_waitlist_and_free_periods(self):
        self.resource.available_from = time(9, 0)
        self.resource.available_to = time(12, 0)
        self.resource.save(update_fields=['available_from', 'available_to'])

        target_date = timezone.localdate() + timedelta(days=3)
        approved_start = timezone.make_aware(datetime.combine(target_date, time(10, 0)))
        approved_end = timezone.make_aware(datetime.combine(target_date, time(11, 0)))
        waitlist_start = timezone.make_aware(datetime.combine(target_date, time(11, 0)))
        waitlist_end = timezone.make_aware(datetime.combine(target_date, time(11, 30)))

        Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Cal',
            last_name='Booked',
            department='CSE',
            id_number='ID-CD1',
            purpose='CLASS',
            purpose_description='Booked slot',
            title='Booked slot',
            start_time=approved_start,
            end_time=approved_end,
            status='APPROVED',
        )
        Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Cal',
            last_name='Wait',
            department='CSE',
            id_number='ID-CD2',
            purpose='EVENT',
            purpose_description='Waitlisted slot',
            title='Waitlisted slot',
            start_time=waitlist_start,
            end_time=waitlist_end,
            status='WAITLIST',
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('calendar_day_details'),
            {'date': target_date.strftime('%Y-%m-%d')},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload['ok'])
        resource_item = next((item for item in payload['resources'] if item['id'] == self.resource.id), None)
        self.assertIsNotNone(resource_item)
        self.assertEqual(len(resource_item['booked_slots']), 1)
        self.assertEqual(len(resource_item['waitlist_slots']), 1)
        free_labels = {item['label'] for item in resource_item['free_periods']}
        self.assertIn('09:00 - 10:00', free_labels)
        self.assertIn('11:00 - 12:00', free_labels)

    def test_calendar_day_details_includes_maintenance_logs(self):
        target_date = timezone.localdate() + timedelta(days=3)
        blackout = ResourceBlackout.objects.create(
            resource=self.resource,
            start_time=timezone.make_aware(datetime.combine(target_date, time(8, 30))),
            end_time=timezone.make_aware(datetime.combine(target_date, time(10, 15))),
            is_active=True,
            reason='A/C service',
            created_by=self.admin_user,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('calendar_day_details'),
            {'date': target_date.strftime('%Y-%m-%d')},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        resource_item = next((item for item in payload['resources'] if item['id'] == self.resource.id), None)
        self.assertIsNotNone(resource_item)
        self.assertEqual(len(resource_item['maintenance_slots']), 1)
        self.assertIn('Maintenance', resource_item['maintenance_slots'][0]['label'])
        self.assertEqual(payload['summary']['maintenance_count'], 1)

    def test_resend_qr_slip_email_sends_pdf_attachment_for_approved_booking(self):
        self.user.email = 'normal1@example.com'
        self.user.save(update_fields=['email'])
        mail.outbox = []
        start = timezone.now() + timedelta(days=1, hours=2)
        booking = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Normal',
            last_name='User',
            department='CSE',
            id_number='ID-RS1',
            purpose='CLASS',
            purpose_description='Approved slot for resend',
            title='Approved slot for resend',
            start_time=start,
            end_time=start + timedelta(hours=1),
            status='APPROVED',
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('resend_qr_slip_email', args=[booking.id]),
            {'next': reverse('booking_history')},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('booking_history'))
        self.assertGreaterEqual(len(mail.outbox), 1)
        sent_mail = mail.outbox[-1]
        self.assertIn('Booking QR Slip Re-Sent', sent_mail.subject)
        attachment_names = [attachment[0] for attachment in sent_mail.attachments if isinstance(attachment, tuple)]
        self.assertIn(f'booking-{booking.id}-qr-slip.pdf', attachment_names)

    def test_resend_qr_slip_email_rejects_non_approved_booking(self):
        self.user.email = 'normal1@example.com'
        self.user.save(update_fields=['email'])
        mail.outbox = []
        start = timezone.now() + timedelta(days=1)
        booking = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Normal',
            last_name='User',
            department='CSE',
            id_number='ID-RS2',
            purpose='EVENT',
            purpose_description='Waitlisted slot for resend guard',
            title='Waitlisted slot for resend guard',
            start_time=start,
            end_time=start + timedelta(hours=1),
            status='WAITLIST',
        )
        self.client.force_login(self.user)

        response = self.client.post(reverse('resend_qr_slip_email', args=[booking.id]))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 0)


class ScannerAutoFlowTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_user(
            username='scanner_admin',
            password='pass12345',
            is_staff=True,
            is_superuser=True,
            is_active=True,
        )
        self.user = User.objects.create_user(
            username='scanner_user',
            password='pass12345',
            is_active=True,
        )
        self.waitlist_user = User.objects.create_user(
            username='waitlist_user',
            password='pass12345',
            is_active=True,
        )
        self.resource = Resource.objects.create(
            name='BCA Lab 1',
            resource_type='LAB',
            capacity=50,
            location='Tech Block',
            is_active=True,
        )
        self.client.force_login(self.admin_user)

    def test_auto_scan_checks_in_when_booking_is_active(self):
        now = timezone.now()
        booking = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Scan',
            last_name='User',
            department='CSE',
            id_number='SCAN-001',
            purpose='CLASS',
            purpose_description='Lab session',
            title='Lab session',
            start_time=now - timedelta(minutes=15),
            end_time=now + timedelta(minutes=45),
            status='APPROVED',
        )

        response = self.client.post(
            reverse('process_checkin_action'),
            {'token': booking.check_in_token, 'action': 'auto'},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['action'], 'checkin')
        self.assertIn('time_remaining_message', payload)
        self.assertGreater(payload.get('time_remaining_seconds', 0), 0)
        booking.refresh_from_db()
        self.assertIsNotNone(booking.checked_in_at)
        self.assertIsNone(booking.checked_out_at)
        self.assertEqual(booking.status, 'APPROVED')

    def test_auto_scan_requires_confirmation_for_early_checkout(self):
        now = timezone.now()
        booking = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Scan',
            last_name='User',
            department='CSE',
            id_number='SCAN-002',
            purpose='CLASS',
            purpose_description='Lab session',
            title='Lab session',
            start_time=now - timedelta(minutes=30),
            end_time=now + timedelta(minutes=40),
            status='APPROVED',
            checked_in_at=now - timedelta(minutes=10),
            checked_in_by=self.admin_user,
        )

        response = self.client.post(
            reverse('process_checkin_action'),
            {'token': booking.check_in_token, 'action': 'auto'},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload['ok'])
        self.assertTrue(payload['requires_confirmation'])
        self.assertEqual(payload['confirmation_action'], 'checkout')
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'APPROVED')
        self.assertIsNone(booking.checked_out_at)

    def test_confirmed_early_checkout_promotes_waitlisted_booking(self):
        now = timezone.now()
        booking = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Scan',
            last_name='User',
            department='CSE',
            id_number='SCAN-003',
            purpose='CLASS',
            purpose_description='Lab session',
            title='Lab session',
            start_time=now - timedelta(minutes=30),
            end_time=now + timedelta(minutes=35),
            status='APPROVED',
            checked_in_at=now - timedelta(minutes=12),
            checked_in_by=self.admin_user,
        )
        waitlisted = Booking.objects.create(
            user=self.waitlist_user,
            resource=self.resource,
            first_name='Wait',
            last_name='Listed',
            department='CSE',
            id_number='WAIT-100',
            purpose='EVENT',
            purpose_description='Backup lab usage',
            title='Backup slot',
            start_time=now + timedelta(minutes=5),
            end_time=now + timedelta(minutes=55),
            status='WAITLIST',
        )

        response = self.client.post(
            reverse('process_checkin_action'),
            {'token': booking.check_in_token, 'action': 'auto', 'confirm_checkout': '1'},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['action'], 'checkout')
        self.assertEqual(payload['promoted_booking_id'], waitlisted.id)

        booking.refresh_from_db()
        waitlisted.refresh_from_db()
        self.assertEqual(booking.status, 'COMPLETED')
        self.assertIsNotNone(booking.checked_out_at)
        self.assertEqual(waitlisted.status, 'APPROVED')
        self.assertTrue(
            Notification.objects.filter(
                user=self.waitlist_user,
                message__contains='auto-approved',
            ).exists()
        )

    def test_series_qr_token_checks_in_active_occurrence(self):
        now = timezone.now()
        series_group = 'seriesqr01'
        active = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Series',
            last_name='User',
            department='CSE',
            id_number='SCAN-SER-1',
            purpose='CLASS',
            purpose_description='Series active slot',
            title='Series active slot',
            start_time=now - timedelta(minutes=5),
            end_time=now + timedelta(minutes=50),
            status='APPROVED',
            recurrence_group=series_group,
            recurrence_pattern='DAILY',
            recurrence_index=1,
            recurrence_count=2,
        )
        upcoming = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Series',
            last_name='User',
            department='CSE',
            id_number='SCAN-SER-2',
            purpose='CLASS',
            purpose_description='Series upcoming slot',
            title='Series upcoming slot',
            start_time=now + timedelta(days=1),
            end_time=now + timedelta(days=1, hours=1),
            status='APPROVED',
            recurrence_group=series_group,
            recurrence_pattern='DAILY',
            recurrence_index=2,
            recurrence_count=2,
        )

        response = self.client.post(
            reverse('process_checkin_action'),
            {'token': f'series:{series_group}', 'action': 'auto'},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['action'], 'checkin')
        self.assertEqual(payload['booking_id'], active.id)
        active.refresh_from_db()
        upcoming.refresh_from_db()
        self.assertIsNotNone(active.checked_in_at)
        self.assertIsNone(upcoming.checked_in_at)


class NoShowAutomationTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_user(
            username='noshow_admin',
            password='pass12345',
            is_staff=True,
            is_superuser=True,
            is_active=True,
        )
        self.user = User.objects.create_user(
            username='noshow_user',
            password='pass12345',
            email='noshow_user@example.com',
            is_active=True,
        )
        self.waitlist_user = User.objects.create_user(
            username='noshow_wait',
            password='pass12345',
            email='noshow_wait@example.com',
            is_active=True,
        )
        self.resource = Resource.objects.create(
            name='Seminar Hall B',
            resource_type='HALL',
            capacity=120,
            location='Main Block',
            is_active=True,
        )
        self.client.force_login(self.admin_user)

    def test_manage_requests_marks_no_show_after_10_minutes_and_promotes_waitlist(self):
        mail.outbox = []
        now = timezone.now()
        approved = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='No',
            last_name='Show',
            department='CSE',
            id_number='NS-001',
            purpose='EVENT',
            purpose_description='Presentation',
            title='Presentation',
            start_time=now - timedelta(minutes=NO_SHOW_GRACE_MINUTES + 1),
            end_time=now + timedelta(minutes=50),
            status='APPROVED',
        )
        waitlisted = Booking.objects.create(
            user=self.waitlist_user,
            resource=self.resource,
            first_name='Wait',
            last_name='User',
            department='CSE',
            id_number='WL-001',
            purpose='EVENT',
            purpose_description='Backup request',
            title='Backup request',
            start_time=now + timedelta(minutes=5),
            end_time=now + timedelta(minutes=45),
            status='WAITLIST',
        )

        response = self.client.get(reverse('manage_requests'))

        self.assertEqual(response.status_code, 200)
        approved.refresh_from_db()
        waitlisted.refresh_from_db()
        self.assertEqual(approved.status, 'NO_SHOW')
        self.assertTrue(approved.no_show_marked)
        self.assertEqual(waitlisted.status, 'APPROVED')
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                message__contains='No-show warning',
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                user=self.waitlist_user,
                message__contains='auto-approved',
            ).exists()
        )
        self.assertTrue(any('No-Show Warning' in sent.subject for sent in mail.outbox))

    def test_manage_requests_does_not_mark_no_show_before_10_minutes(self):
        now = timezone.now()
        booking = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='No',
            last_name='Show',
            department='CSE',
            id_number='NS-002',
            purpose='CLASS',
            purpose_description='Lab',
            title='Lab',
            start_time=now - timedelta(minutes=NO_SHOW_GRACE_MINUTES - 1),
            end_time=now + timedelta(minutes=40),
            status='APPROVED',
        )

        response = self.client.get(reverse('manage_requests'))

        self.assertEqual(response.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'APPROVED')
        self.assertFalse(booking.no_show_marked)

    def test_manage_requests_auto_checkouts_overdue_checked_in_booking_with_slot_over_warning(self):
        mail.outbox = []
        now = timezone.now()
        overdue = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Late',
            last_name='Checkout',
            department='CSE',
            id_number='AC-001',
            purpose='CLASS',
            purpose_description='Overdue checked-in booking',
            title='Overdue checked-in booking',
            start_time=now - timedelta(hours=2),
            end_time=now - timedelta(minutes=2),
            status='APPROVED',
            checked_in_at=now - timedelta(hours=1, minutes=45),
            checked_in_by=self.admin_user,
        )
        waitlisted = Booking.objects.create(
            user=self.waitlist_user,
            resource=self.resource,
            first_name='Wait',
            last_name='Auto',
            department='CSE',
            id_number='AC-WAIT-1',
            purpose='EVENT',
            purpose_description='Waitlisted follow-up',
            title='Waitlisted follow-up',
            start_time=now + timedelta(minutes=5),
            end_time=now + timedelta(minutes=55),
            status='WAITLIST',
        )

        response = self.client.get(reverse('manage_requests'))

        self.assertEqual(response.status_code, 200)
        overdue.refresh_from_db()
        waitlisted.refresh_from_db()
        self.assertEqual(overdue.status, 'COMPLETED')
        self.assertIsNotNone(overdue.checked_out_at)
        self.assertEqual(waitlisted.status, 'APPROVED')
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                message__contains='Slot-over warning',
            ).exists()
        )
        self.assertTrue(any('Slot Over Warning' in sent.subject for sent in mail.outbox))

    def test_manage_requests_does_not_auto_checkout_before_slot_end(self):
        now = timezone.now()
        booking = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='On',
            last_name='Time',
            department='CSE',
            id_number='AC-002',
            purpose='CLASS',
            purpose_description='Not yet ended',
            title='Not yet ended',
            start_time=now - timedelta(minutes=30),
            end_time=now + timedelta(minutes=10),
            status='APPROVED',
            checked_in_at=now - timedelta(minutes=25),
            checked_in_by=self.admin_user,
        )

        response = self.client.get(reverse('manage_requests'))

        self.assertEqual(response.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'APPROVED')
        self.assertIsNone(booking.checked_out_at)

    def test_manage_requests_sends_slot_ending_soon_alert_once(self):
        mail.outbox = []
        now = timezone.now()
        booking = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Ending',
            last_name='Soon',
            department='CSE',
            id_number='END-001',
            purpose='CLASS',
            purpose_description='Ending soon reminder',
            title='Ending soon reminder',
            start_time=now - timedelta(hours=1),
            end_time=now + timedelta(minutes=max(SLOT_ENDING_SOON_MINUTES - 2, 1)),
            status='APPROVED',
            checked_in_at=now - timedelta(minutes=20),
            checked_in_by=self.admin_user,
        )

        response = self.client.get(reverse('manage_requests'))
        self.assertEqual(response.status_code, 200)
        booking.refresh_from_db()
        self.assertIsNotNone(booking.ending_soon_alert_sent_at)

        reminder_qs = Notification.objects.filter(
            user=self.user,
            message__contains=f"Slot ending soon: Booking #{booking.id}",
        )
        self.assertEqual(reminder_qs.count(), 1)
        self.assertTrue(any('Slot Ending Soon Reminder' in sent.subject for sent in mail.outbox))

        response = self.client.get(reverse('manage_requests'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            Notification.objects.filter(
                user=self.user,
                message__contains=f"Slot ending soon: Booking #{booking.id}",
            ).count(),
            1,
        )
        reminder_email_count = sum(1 for sent in mail.outbox if 'Slot Ending Soon Reminder' in sent.subject)
        self.assertEqual(reminder_email_count, 1)

    def test_manage_requests_sends_checkin_reminder_before_10_minutes_once(self):
        mail.outbox = []
        now = timezone.now()
        booking = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Checkin',
            last_name='Reminder',
            department='CSE',
            id_number='CHK-001',
            purpose='CLASS',
            purpose_description='Upcoming slot reminder',
            title='Upcoming slot reminder',
            start_time=now + timedelta(minutes=max(EARLY_CHECKIN_WINDOW_MINUTES - 2, 1)),
            end_time=now + timedelta(hours=1),
            status='APPROVED',
            checked_in_at=None,
            checked_out_at=None,
        )

        response = self.client.get(reverse('manage_requests'))
        self.assertEqual(response.status_code, 200)
        booking.refresh_from_db()
        self.assertIsNotNone(booking.checkin_reminder_sent_at)
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                message__contains=f"Check-in reminder: Booking #{booking.id}",
            ).exists()
        )
        self.assertTrue(any('Check-In Reminder' in sent.subject for sent in mail.outbox))

        response = self.client.get(reverse('manage_requests'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            Notification.objects.filter(
                user=self.user,
                message__contains=f"Check-in reminder: Booking #{booking.id}",
            ).count(),
            1,
        )
        reminder_email_count = sum(1 for sent in mail.outbox if 'Check-In Reminder' in sent.subject)
        self.assertEqual(reminder_email_count, 1)

    def test_booking_automation_command_sends_checkin_reminder_once(self):
        mail.outbox = []
        now = timezone.now()
        booking = Booking.objects.create(
            user=self.user,
            resource=self.resource,
            first_name='Cmd',
            last_name='Reminder',
            department='CSE',
            id_number='CHK-CMD-001',
            purpose='CLASS',
            purpose_description='Command-driven check-in reminder',
            title='Command-driven check-in reminder',
            start_time=now + timedelta(minutes=max(EARLY_CHECKIN_WINDOW_MINUTES - 1, 1)),
            end_time=now + timedelta(hours=1),
            status='APPROVED',
        )
        output = StringIO()

        call_command('run_booking_automation', stdout=output, quiet=True)
        booking.refresh_from_db()
        self.assertIsNotNone(booking.checkin_reminder_sent_at)
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                message__contains=f"Check-in reminder: Booking #{booking.id}",
            ).exists()
        )
        self.assertTrue(any('Check-In Reminder' in sent.subject for sent in mail.outbox))

        call_command('run_booking_automation', stdout=output, quiet=True)
        self.assertEqual(
            Notification.objects.filter(
                user=self.user,
                message__contains=f"Check-in reminder: Booking #{booking.id}",
            ).count(),
            1,
        )
        reminder_email_count = sum(1 for sent in mail.outbox if 'Check-In Reminder' in sent.subject)
        self.assertEqual(reminder_email_count, 1)
