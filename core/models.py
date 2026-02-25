import secrets

from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone

class Department(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=150, unique=True)
    total_semesters = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f"{self.code} - {self.name}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self.sync_semesters()

    def sync_semesters(self):
        expected_numbers = set(range(1, self.total_semesters + 1))
        existing = {semester.number: semester for semester in self.semesters.all()}

        for number in expected_numbers:
            if number not in existing:
                Semester.objects.create(
                    department=self,
                    number=number,
                    is_active=True,
                )

        for number, semester in existing.items():
            if number not in expected_numbers:
                semester.delete()


class Semester(models.Model):
    department = models.ForeignKey(Department, on_delete=models.CASCADE, related_name='semesters')
    number = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=10, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['department__name', 'number']
        constraints = [
            models.UniqueConstraint(fields=['department', 'number'], name='unique_department_semester_number'),
            models.UniqueConstraint(fields=['department', 'name'], name='unique_department_semester_name'),
        ]

    def __str__(self):
        return f"{self.department.code} - {self.name or f'S{self.number}'}"

    def save(self, *args, **kwargs):
        self.name = f"S{self.number}"
        super().save(*args, **kwargs)

class Profile(models.Model):
    ROLE_CHOICES = [
        ('STUDENT', 'Student'),
        ('STAFF', 'Staff'),
        ('ADMIN', 'Admin'),
    ]
    GENDER_CHOICES = [ # New Gender Choices
        ('M', 'Male'),
        ('F', 'Female'),
        ('O', 'Other'), # Optional: include 'Other'
    ]
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default='STUDENT')
    id_number = models.CharField(max_length=20, blank=True)
    department = models.CharField(max_length=20, blank=True)
    semester = models.CharField(max_length=10, blank=True, null=True)
    phone_number = models.CharField(max_length=15, blank=True)
    gender = models.CharField(max_length=1, choices=GENDER_CHOICES, blank=True, null=True) # New Field
    is_banned = models.BooleanField(default=False)
    is_deleted = models.BooleanField(default=False)
    deleted_at = models.DateTimeField(blank=True, null=True)

    def __str__(self):
        return f"{self.user.username} - {self.role}"

    def save(self, *args, **kwargs):
        if self.user.is_superuser:
            self.role = 'ADMIN'
        if self.is_deleted and self.deleted_at is None:
            self.deleted_at = timezone.now()
        if not self.is_deleted:
            self.deleted_at = None
        super().save(*args, **kwargs)

    def get_department_display(self):
        if not self.department:
            return ""
        department = Department.objects.filter(code=self.department).first()
        return department.name if department else self.department

    def get_semester_display(self):
        if not self.semester:
            return ""
        if not self.department:
            return self.semester
        semester = Semester.objects.filter(
            department__code=self.department,
            name=self.semester
        ).first()
        return semester.name if semester else self.semester

class Notification(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    message = models.TextField()
    event_type = models.CharField(max_length=30, default='GENERAL')
    is_read = models.BooleanField(default=False)
    timestamp = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Notification for {self.user.username}: {self.message[:30]}"

    class Meta:
        ordering = ['-timestamp']


class PasswordResetOTP(models.Model):
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='password_reset_otps',
    )
    otp_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    is_used = models.BooleanField(default=False)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'is_used', 'expires_at']),
        ]

    def __str__(self):
        return f"Password reset OTP for {self.user.username} ({self.created_at:%Y-%m-%d %H:%M})"


class NotificationPreference(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='notification_preferences')
    booking_submitted_in_app = models.BooleanField(default=True)
    booking_submitted_email = models.BooleanField(default=True)
    booking_status_in_app = models.BooleanField(default=True)
    booking_status_email = models.BooleanField(default=True)
    waitlist_in_app = models.BooleanField(default=True)
    waitlist_email = models.BooleanField(default=True)
    admin_alerts_in_app = models.BooleanField(default=True)
    admin_alerts_email = models.BooleanField(default=False)
    security_in_app = models.BooleanField(default=True)
    security_email = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Notification Preference"
        verbose_name_plural = "Notification Preferences"

    def __str__(self):
        return f"Notification Preferences for {self.user.username}"


class APIToken(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='api_token')
    key = models.CharField(max_length=64, unique=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"API token for {self.user.username}"

    @staticmethod
    def generate_unique_key():
        while True:
            key = secrets.token_hex(32)
            if not APIToken.objects.filter(key=key).exists():
                return key

    def rotate(self):
        self.key = self.generate_unique_key()
        self.save(update_fields=['key'])
        return self.key

    def save(self, *args, **kwargs):
        if not self.key:
            self.key = self.generate_unique_key()
        super().save(*args, **kwargs)


class AuditLog(models.Model):
    actor = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='audit_entries',
    )
    action = models.CharField(max_length=120)
    object_type = models.CharField(max_length=100, blank=True)
    object_id = models.CharField(max_length=64, blank=True)
    details = models.TextField(blank=True)
    ip_address = models.GenericIPAddressField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['action', 'created_at']),
            models.Index(fields=['object_type', 'object_id']),
        ]

    def __str__(self):
        actor = self.actor.username if self.actor else 'system'
        return f"{self.action} by {actor} ({self.created_at:%Y-%m-%d %H:%M})"
