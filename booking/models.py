import uuid

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import models

class Resource(models.Model):
    # Define choices for the resource type. 
    # The first value is stored in the DB, the second is displayed to the user.
    RESOURCE_TYPES = [
        ('CLASSROOM', 'Classroom'),
        ('HALL', 'Seminar Hall'),
        ('LAB', 'Laboratory'),
        ('LIBRARY', 'Library Space'),
        ('STUDY_ROOM', 'Study Room'),
        ('TECH_CENTER', 'Technology Center'),
        ('MAKER_SPACE', 'Innovation / Maker Space'),
        ('AUDITORIUM', 'Auditorium'),
        ('GROUND', 'Sports Ground'),
        ('WELLNESS', 'Counseling & Wellness'),
        ('SERVICE_DESK', 'Student Service Desk'),
    ]

    name = models.CharField(max_length=100) # e.g., "Main Auditorium"
    resource_type = models.CharField(max_length=20, choices=RESOURCE_TYPES)
    capacity = models.PositiveIntegerField() # Number of people it can hold
    location = models.CharField(max_length=200)
    description = models.TextField(blank=True, help_text="Details about the resource")
    image1 = models.ImageField(upload_to='resources/', blank=True, null=True)
    image2 = models.ImageField(upload_to='resources/', blank=True, null=True)
    image3 = models.ImageField(upload_to='resources/', blank=True, null=True)
    image4 = models.ImageField(upload_to='resources/', blank=True, null=True)
    available_from = models.TimeField(help_text="Start time of availability", null=True, blank=True)
    available_to = models.TimeField(help_text="End time of availability", null=True, blank=True)
    
    # BooleanField is a True/False checkbox. 
    # verbose_name sets a human-readable label for forms.
    has_av_equipment = models.BooleanField(default=False, verbose_name="Has A/V Equipment")
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.name} ({self.get_resource_type_display()})"


class BookingPolicy(models.Model):
    label = models.CharField(max_length=100, default='Default Booking Policy')
    user_daily_limit = models.PositiveSmallIntegerField(default=3)
    user_weekly_limit = models.PositiveSmallIntegerField(default=8)
    department_daily_limit = models.PositiveSmallIntegerField(default=20)
    department_weekly_limit = models.PositiveSmallIntegerField(default=50)
    auto_approve_duration_hours = models.PositiveSmallIntegerField(default=2)
    checkin_grace_minutes = models.PositiveSmallIntegerField(default=30)
    no_show_grace_minutes = models.PositiveSmallIntegerField(default=10)
    enable_priority_preemption = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Booking Policy"
        verbose_name_plural = "Booking Policies"

    def __str__(self):
        return self.label

    @classmethod
    def get_active(cls):
        policy = cls.objects.order_by('id').first()
        if policy:
            return policy
        return cls.objects.create()

class Booking(models.Model):
    # Status choices for the approval workflow
    STATUS_CHOICES = [
        ('PENDING', 'Pending Approval'),
        ('WAITLIST', 'Waitlisted'),
        ('APPROVED', 'Approved'),
        ('DENIED', 'Denied'),
        ('COMPLETED', 'Completed'),
        ('CANCELLED', 'Cancelled'),
        ('NO_SHOW', 'No Show'),
    ]

    PURPOSE_CHOICES = [
        ('CLASS', 'Regular Class'),
        ('EVENT', 'Event/Seminar'),
        ('EXAM', 'Examination'),
        ('CLUB', 'Club Activity'),
        ('OTHER', 'Other'),
    ]
    RECURRENCE_PATTERN_CHOICES = [
        ('NONE', 'Does not repeat'),
        ('DAILY', 'Daily'),
        ('WEEKLY', 'Weekly'),
    ]
    MAINTENANCE_RESCHEDULE_CHOICES = [
        ('NONE', 'No Maintenance Reschedule Pending'),
        ('PENDING', 'Pending User Confirmation'),
        ('ACCEPTED', 'Accepted by User'),
        ('DECLINED', 'Declined/Cancelled'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    # related_name='bookings' allows us to access all bookings for a resource via resource.bookings.all()
    resource = models.ForeignKey(Resource, on_delete=models.CASCADE, related_name='bookings')
    first_name = models.CharField(max_length=100, default='')
    last_name = models.CharField(max_length=100, default='')
    department = models.CharField(max_length=100, default='')
    semester = models.CharField(max_length=10, blank=True, default='')
    id_number = models.CharField(max_length=50, verbose_name="ID Number", default='')
    purpose = models.CharField(max_length=10, choices=PURPOSE_CHOICES, default='CLASS')
    purpose_description = models.TextField(blank=True, verbose_name="Description of Purpose")
    title = models.CharField(max_length=200, help_text="Event Name or Purpose", blank=True)
    start_time = models.DateTimeField()
    end_time = models.DateTimeField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='PENDING')
    recurrence_group = models.CharField(max_length=32, blank=True, null=True, db_index=True)
    recurrence_pattern = models.CharField(
        max_length=10,
        choices=RECURRENCE_PATTERN_CHOICES,
        default='NONE',
    )
    recurrence_index = models.PositiveSmallIntegerField(default=1)
    recurrence_count = models.PositiveSmallIntegerField(default=1)
    is_series_paused = models.BooleanField(default=False)
    paused_previous_status = models.CharField(max_length=10, blank=True)
    priority_score = models.PositiveIntegerField(default=0)
    check_in_token = models.CharField(max_length=64, unique=True, blank=True, null=True)
    checked_in_at = models.DateTimeField(blank=True, null=True)
    checked_out_at = models.DateTimeField(blank=True, null=True)
    checked_in_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name='checked_in_bookings',
        blank=True,
        null=True,
    )
    maintenance_reschedule_status = models.CharField(
        max_length=10,
        choices=MAINTENANCE_RESCHEDULE_CHOICES,
        default='NONE',
    )
    maintenance_original_start_time = models.DateTimeField(blank=True, null=True)
    maintenance_original_end_time = models.DateTimeField(blank=True, null=True)
    maintenance_suggested_start_time = models.DateTimeField(blank=True, null=True)
    maintenance_suggested_end_time = models.DateTimeField(blank=True, null=True)
    no_show_marked = models.BooleanField(default=False)
    checkin_reminder_sent_at = models.DateTimeField(blank=True, null=True)
    ending_soon_alert_sent_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-start_time']
        verbose_name = "Booking"
        verbose_name_plural = "Bookings"

    def __str__(self):
        return f"{self.title} - {self.resource.name}"

    def clean(self):
        """
        Custom validation.
        """
        # 1. Basic validation: End time must be after start time
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValidationError("End time must be after start time.")

    def save(self, *args, **kwargs):
        if not self.check_in_token:
            self.check_in_token = uuid.uuid4().hex
        self.full_clean()
        super().save(*args, **kwargs)


class ResourceBlackout(models.Model):
    resource = models.ForeignKey(Resource, on_delete=models.CASCADE, related_name='blackouts')
    start_time = models.DateTimeField()
    end_time = models.DateTimeField()
    reason = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name='created_blackouts',
        blank=True,
        null=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-start_time']
        verbose_name = "Resource Blackout"
        verbose_name_plural = "Resource Blackouts"
        indexes = [
            models.Index(fields=['resource', 'is_active', 'start_time', 'end_time']),
        ]

    def __str__(self):
        return f"{self.resource.name} blackout ({self.start_time:%Y-%m-%d %H:%M} - {self.end_time:%Y-%m-%d %H:%M})"

    def clean(self):
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValidationError("Blackout end time must be after start time.")
