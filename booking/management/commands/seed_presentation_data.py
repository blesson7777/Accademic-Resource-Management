import itertools
import random
from collections import Counter
from datetime import datetime, time, timedelta

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from booking.models import Booking, Resource
from booking.services import calculate_priority_score
from core.models import Department, Profile, Semester


DEMO_STAFF_COUNT = 10
DEMO_STUDENT_COUNT = 20
DEMO_BOOKING_TOTAL = 50
DEMO_USER_PREFIX_STAFF = "demo_staff_"
DEMO_USER_PREFIX_STUDENT = "demo_student_"
DEMO_PASSWORD = "DemoPass@123"


class Command(BaseCommand):
    help = (
        "Seed presentation demo data: 10 staff, 20 students, and 50 bookings "
        "distributed across multiple workflow stages."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--seed",
            type=int,
            default=20260217,
            help="Deterministic random seed for reproducible demo data.",
        )
        parser.add_argument(
            "--reset-users",
            action="store_true",
            help=(
                "Delete and recreate all demo users (and their related data) before seeding. "
                "Without this flag, existing demo users are reused."
            ),
        )

    def handle(self, *args, **options):
        rng = random.Random(options["seed"])

        with transaction.atomic():
            departments = self._ensure_departments()
            resources = self._ensure_resources()

            if options["reset_users"]:
                self._reset_demo_users()

            staff_users = self._ensure_demo_staff(departments)
            student_users = self._ensure_demo_students(departments, rng)
            demo_users = staff_users + student_users
            profiles = self._load_profiles(demo_users)

            existing_bookings = Booking.objects.filter(user__in=demo_users)
            deleted_count = existing_bookings.count()
            if deleted_count:
                existing_bookings.delete()

            status_counter = Counter()
            created_bookings = []
            admin_user = User.objects.filter(is_staff=True, is_superuser=True).first()
            purpose_codes = [choice[0] for choice in Booking.PURPOSE_CHOICES]

            staff_cycle = itertools.cycle(staff_users)
            student_cycle = itertools.cycle(student_users)
            all_cycle = itertools.cycle(demo_users)

            def next_user(group="all"):
                if group == "staff":
                    return next(staff_cycle)
                if group == "student":
                    return next(student_cycle)
                return next(all_cycle)

            def localized_slot(day_offset, hour_value, minute_value=0):
                target_date = timezone.localdate() + timedelta(days=day_offset)
                return timezone.make_aware(datetime.combine(target_date, time(hour_value, minute_value)))

            def create_booking(
                *,
                user,
                resource,
                start_time,
                end_time,
                status,
                purpose,
                description_suffix,
                recurrence_group="",
                recurrence_index=1,
                recurrence_count=1,
            ):
                profile = profiles[user.id]
                title = f"[DEMO] {dict(Booking.PURPOSE_CHOICES).get(purpose, purpose)} - {user.last_name or user.username}"
                booking = Booking(
                    user=user,
                    resource=resource,
                    first_name=user.first_name or user.username,
                    last_name=user.last_name or "Demo",
                    department=profile.department,
                    semester=profile.semester or "",
                    id_number=profile.id_number or f"DEMO-{user.id}",
                    purpose=purpose,
                    purpose_description=f"Presentation demo slot ({description_suffix}).",
                    title=title,
                    start_time=start_time,
                    end_time=end_time,
                    status=status,
                    recurrence_group=recurrence_group or None,
                    recurrence_index=recurrence_index,
                    recurrence_count=recurrence_count,
                    priority_score=calculate_priority_score(user, purpose),
                )
                if status == "COMPLETED":
                    booking.checked_in_at = start_time + timedelta(minutes=5)
                    booking.checked_out_at = end_time
                    booking.checked_in_by = admin_user
                elif status == "NO_SHOW":
                    booking.no_show_marked = True
                booking.save()
                created_bookings.append(booking)
                status_counter[status] += 1
                return booking

            approved_slots = []

            # Recurring approved series (3 weekly occurrences)
            approved_series_group = "DEMO-APR-SERIES-1"
            approved_series_start = localized_slot(2, 9, 0)
            for idx in range(3):
                start_time = approved_series_start + timedelta(days=7 * idx)
                end_time = start_time + timedelta(hours=2)
                booking = create_booking(
                    user=next_user("staff"),
                    resource=resources[idx % len(resources)],
                    start_time=start_time,
                    end_time=end_time,
                    status="APPROVED",
                    purpose=purpose_codes[(idx + 1) % len(purpose_codes)],
                    description_suffix="approved recurring",
                    recurrence_group=approved_series_group,
                    recurrence_index=idx + 1,
                    recurrence_count=3,
                )
                approved_slots.append((booking.resource, booking.start_time, booking.end_time))

            # Recurring pending series (3 daily occurrences)
            pending_series_group = "DEMO-PEN-SERIES-1"
            pending_series_start = localized_slot(3, 14, 0)
            for idx in range(3):
                start_time = pending_series_start + timedelta(days=idx)
                end_time = start_time + timedelta(hours=2)
                create_booking(
                    user=next_user("student"),
                    resource=resources[(idx + 1) % len(resources)],
                    start_time=start_time,
                    end_time=end_time,
                    status="PENDING",
                    purpose=purpose_codes[(idx + 2) % len(purpose_codes)],
                    description_suffix="pending recurring",
                    recurrence_group=pending_series_group,
                    recurrence_index=idx + 1,
                    recurrence_count=3,
                )

            # Recurring waitlist series (2 weekly occurrences)
            waitlist_series_group = "DEMO-WAIT-SERIES-1"
            waitlist_series_start = localized_slot(2, 10, 0)
            for idx in range(2):
                start_time = waitlist_series_start + timedelta(days=7 * idx)
                end_time = start_time + timedelta(hours=2)
                create_booking(
                    user=next_user("student"),
                    resource=resources[(idx + 2) % len(resources)],
                    start_time=start_time,
                    end_time=end_time,
                    status="WAITLIST",
                    purpose=purpose_codes[(idx + 3) % len(purpose_codes)],
                    description_suffix="waitlist recurring",
                    recurrence_group=waitlist_series_group,
                    recurrence_index=idx + 1,
                    recurrence_count=2,
                )

            # Additional approved bookings (9)
            for idx in range(9):
                day_offset = 1 + (idx // 3)
                hour_value = 11 + ((idx % 3) * 3)
                start_time = localized_slot(day_offset, hour_value)
                end_time = start_time + timedelta(hours=2)
                booking = create_booking(
                    user=next_user("all"),
                    resource=resources[idx % len(resources)],
                    start_time=start_time,
                    end_time=end_time,
                    status="APPROVED",
                    purpose=purpose_codes[rng.randrange(len(purpose_codes))],
                    description_suffix="approved single",
                )
                approved_slots.append((booking.resource, booking.start_time, booking.end_time))

            # Additional pending bookings (7)
            for idx in range(7):
                day_offset = 4 + (idx // 3)
                hour_value = 9 + ((idx % 3) * 2)
                start_time = localized_slot(day_offset, hour_value)
                end_time = start_time + timedelta(hours=1, minutes=30)
                create_booking(
                    user=next_user("student"),
                    resource=resources[(idx + 1) % len(resources)],
                    start_time=start_time,
                    end_time=end_time,
                    status="PENDING",
                    purpose=purpose_codes[rng.randrange(len(purpose_codes))],
                    description_suffix="pending single",
                )

            # Additional waitlist bookings (8), intentionally overlapping approved slots
            for idx in range(8):
                resource, approved_start, approved_end = approved_slots[idx % len(approved_slots)]
                start_time = approved_start + timedelta(minutes=30)
                end_time = min(approved_end + timedelta(minutes=30), start_time + timedelta(hours=2))
                if end_time <= start_time:
                    end_time = start_time + timedelta(hours=1)
                create_booking(
                    user=next_user("student"),
                    resource=resource,
                    start_time=start_time,
                    end_time=end_time,
                    status="WAITLIST",
                    purpose=purpose_codes[rng.randrange(len(purpose_codes))],
                    description_suffix="waitlist overlap",
                )

            # Completed bookings (8)
            for idx in range(8):
                day_offset = -(2 + (idx // 3))
                hour_value = 9 + ((idx % 3) * 2)
                start_time = localized_slot(day_offset, hour_value)
                end_time = start_time + timedelta(hours=2)
                create_booking(
                    user=next_user("all"),
                    resource=resources[idx % len(resources)],
                    start_time=start_time,
                    end_time=end_time,
                    status="COMPLETED",
                    purpose=purpose_codes[rng.randrange(len(purpose_codes))],
                    description_suffix="completed historical",
                )

            # No-show bookings (5)
            for idx in range(5):
                day_offset = -(3 + (idx // 2))
                hour_value = 11 + ((idx % 2) * 2)
                start_time = localized_slot(day_offset, hour_value)
                end_time = start_time + timedelta(hours=2)
                create_booking(
                    user=next_user("student"),
                    resource=resources[(idx + 2) % len(resources)],
                    start_time=start_time,
                    end_time=end_time,
                    status="NO_SHOW",
                    purpose=purpose_codes[rng.randrange(len(purpose_codes))],
                    description_suffix="no-show historical",
                )

            # Cancelled bookings (5)
            for idx in range(5):
                day_offset = 2 + (idx // 2)
                hour_value = 15 + ((idx % 2) * 2)
                start_time = localized_slot(day_offset, hour_value)
                end_time = start_time + timedelta(hours=1, minutes=30)
                create_booking(
                    user=next_user("staff"),
                    resource=resources[(idx + 3) % len(resources)],
                    start_time=start_time,
                    end_time=end_time,
                    status="CANCELLED",
                    purpose=purpose_codes[rng.randrange(len(purpose_codes))],
                    description_suffix="cancelled workflow",
                )

            if len(created_bookings) != DEMO_BOOKING_TOTAL:
                raise RuntimeError(
                    f"Expected {DEMO_BOOKING_TOTAL} demo bookings, created {len(created_bookings)}"
                )

        self.stdout.write(self.style.SUCCESS("Presentation demo data prepared successfully."))
        self.stdout.write(f"Demo staff users: {len(staff_users)}")
        self.stdout.write(f"Demo student users: {len(student_users)}")
        self.stdout.write(f"Demo bookings created: {len(created_bookings)}")
        self.stdout.write("Booking status distribution:")
        for status, count in sorted(status_counter.items()):
            self.stdout.write(f"  - {status}: {count}")
        self.stdout.write("")
        self.stdout.write(f"Default password for all demo users: {DEMO_PASSWORD}")

    def _ensure_departments(self):
        definitions = [
            ("CSE", "Computer Science and Engineering", 8),
            ("ECE", "Electronics and Communication Engineering", 8),
            ("MECH", "Mechanical Engineering", 8),
            ("CIVIL", "Civil Engineering", 8),
            ("MBA", "Business Administration", 4),
        ]
        result = []
        for code, name, semesters in definitions:
            department, _ = Department.objects.get_or_create(
                code=code,
                defaults={
                    "name": name,
                    "total_semesters": semesters,
                    "is_active": True,
                },
            )
            changed = False
            if department.name != name:
                department.name = name
                changed = True
            if department.total_semesters != semesters:
                department.total_semesters = semesters
                changed = True
            if not department.is_active:
                department.is_active = True
                changed = True
            if changed:
                department.save()
            result.append(department)
        return result

    def _ensure_resources(self):
        resource_specs = [
            ("Demo Seminar Hall A", "HALL", 150, "Main Block"),
            ("Demo Seminar Hall B", "HALL", 120, "Main Block"),
            ("Demo Lab 1", "LAB", 60, "Tech Wing"),
            ("Demo Lab 2", "LAB", 45, "Tech Wing"),
            ("Demo Ground A", "GROUND", 300, "Sports Campus"),
            ("Demo Ground B", "GROUND", 250, "Sports Campus"),
        ]
        resources = []
        for idx, (name, resource_type, capacity, location) in enumerate(resource_specs):
            resource, _ = Resource.objects.get_or_create(
                name=name,
                defaults={
                    "resource_type": resource_type,
                    "capacity": capacity,
                    "location": location,
                    "description": "Presentation demo resource",
                    "available_from": time(8, 0),
                    "available_to": time(20, 0),
                    "has_av_equipment": idx < 4,
                    "is_active": True,
                },
            )
            resource.resource_type = resource_type
            resource.capacity = capacity
            resource.location = location
            resource.description = "Presentation demo resource"
            resource.available_from = time(8, 0)
            resource.available_to = time(20, 0)
            resource.has_av_equipment = idx < 4
            resource.is_active = True
            resource.save()
            resources.append(resource)
        return resources

    def _reset_demo_users(self):
        demo_users_qs = User.objects.filter(
            username__regex=rf"^({DEMO_USER_PREFIX_STAFF}|{DEMO_USER_PREFIX_STUDENT})\d+$"
        )
        if demo_users_qs.exists():
            demo_users_qs.delete()

    def _ensure_demo_staff(self, departments):
        staff_users = []
        department_cycle = itertools.cycle(departments)
        gender_cycle = itertools.cycle(["M", "F", "O"])
        for idx in range(1, DEMO_STAFF_COUNT + 1):
            username = f"{DEMO_USER_PREFIX_STAFF}{idx:02d}"
            first_name = f"Staff{idx:02d}"
            last_name = "Presenter"
            email = f"{username}@ars.demo"
            department = next(department_cycle)
            user, _ = User.objects.get_or_create(
                username=username,
                defaults={
                    "first_name": first_name,
                    "last_name": last_name,
                    "email": email,
                    "is_active": True,
                    "is_staff": False,
                    "is_superuser": False,
                },
            )
            user.first_name = first_name
            user.last_name = last_name
            user.email = email
            user.is_active = True
            user.is_staff = False
            user.is_superuser = False
            user.set_password(DEMO_PASSWORD)
            user.save()

            profile, _ = Profile.objects.get_or_create(user=user)
            profile.role = "STAFF"
            profile.id_number = f"DSTF{idx:03d}"
            profile.department = department.code
            profile.semester = ""
            profile.phone_number = f"900000{idx:04d}"[-10:]
            profile.gender = next(gender_cycle)
            profile.is_banned = False
            profile.is_deleted = False
            profile.save()
            staff_users.append(user)
        return staff_users

    def _ensure_demo_students(self, departments, rng):
        student_users = []
        gender_cycle = itertools.cycle(["M", "F", "O"])
        for idx in range(1, DEMO_STUDENT_COUNT + 1):
            username = f"{DEMO_USER_PREFIX_STUDENT}{idx:02d}"
            first_name = f"Student{idx:02d}"
            last_name = "Presenter"
            email = f"{username}@ars.demo"
            department = departments[idx % len(departments)]
            semester = (
                Semester.objects.filter(department=department, is_active=True).order_by("number").first()
            )
            user, _ = User.objects.get_or_create(
                username=username,
                defaults={
                    "first_name": first_name,
                    "last_name": last_name,
                    "email": email,
                    "is_active": True,
                    "is_staff": False,
                    "is_superuser": False,
                },
            )
            user.first_name = first_name
            user.last_name = last_name
            user.email = email
            user.is_active = True
            user.is_staff = False
            user.is_superuser = False
            user.set_password(DEMO_PASSWORD)
            user.save()

            profile, _ = Profile.objects.get_or_create(user=user)
            profile.role = "STUDENT"
            profile.id_number = f"DSTD{idx:03d}"
            profile.department = department.code
            profile.semester = semester.name if semester else ""
            profile.phone_number = f"910000{idx:04d}"[-10:]
            profile.gender = next(gender_cycle)
            profile.is_banned = False
            profile.is_deleted = False
            profile.save()
            student_users.append(user)
        return student_users

    def _load_profiles(self, users):
        profiles = Profile.objects.filter(user__in=users)
        mapping = {}
        for profile in profiles:
            if not profile.department:
                profile.department = "CSE"
            mapping[profile.user_id] = profile
        return mapping
