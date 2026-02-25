from django import forms
from django.utils import timezone
from .models import Booking, BookingPolicy, Resource, ResourceBlackout
from core.models import Department, Semester
from .services import has_blackout_overlap

class BookingForm(forms.ModelForm):
    RECURRENCE_PATTERN_CHOICES = Booking.RECURRENCE_PATTERN_CHOICES

    department = forms.ModelChoiceField(
        queryset=Department.objects.none(),
        required=True,
        empty_label='--- Select Department ---',
        widget=forms.Select(attrs={'class': 'form-select'})
    )
    semester = forms.ModelChoiceField(
        queryset=Semester.objects.none(),
        required=False,
        empty_label='--- Select Semester ---',
        widget=forms.Select(attrs={'class': 'form-select'})
    )
    is_recurring = forms.BooleanField(required=False, initial=False)
    recurrence_pattern = forms.ChoiceField(choices=RECURRENCE_PATTERN_CHOICES, required=False, initial='NONE')
    recurrence_count = forms.IntegerField(required=False, min_value=1, max_value=12, initial=1)
    join_waitlist_if_conflict = forms.BooleanField(required=False, initial=True)

    def __init__(self, *args, **kwargs):
        self.resource = kwargs.pop('resource', None)
        self.user = kwargs.pop('user', None)
        super(BookingForm, self).__init__(*args, **kwargs)
        
        # Client-side validation attributes
        now = timezone.now()
        ten_days_later = now + timezone.timedelta(days=10)
        
        # Format for Flatpickr (YYYY-MM-DD HH:MM)
        min_datetime_flatpickr = now.strftime('%Y-%m-%d %H:%M')
        max_datetime_flatpickr = ten_days_later.strftime('%Y-%m-%d %H:%M')

        # Resource's available time
        min_time_flatpickr = None
        max_time_flatpickr = None
        if self.resource:
            if self.resource.available_from:
                min_time_flatpickr = self.resource.available_from.strftime('%H:%M')
            if self.resource.available_to:
                max_time_flatpickr = self.resource.available_to.strftime('%H:%M')
        
        # Update widgets to work with Flatpickr
        self.fields['start_time'].widget = forms.TextInput(attrs={
            'class': 'form-control flatpickr-input', # Add flatpickr class
            'id': 'datetimepicker1',
            'autocomplete': 'off',
            'data-min-date': min_datetime_flatpickr, # For Flatpickr initialization
            'data-max-date': max_datetime_flatpickr, # For Flatpickr initialization
            'data-min-time': min_time_flatpickr, # For Flatpickr initialization
            'data-max-time': max_time_flatpickr, # For Flatpickr initialization
            'placeholder': 'Select Start Date and Time'
        })
        self.fields['end_time'].widget = forms.TextInput(attrs={
            'class': 'form-control flatpickr-input', # Add flatpickr class
            'id': 'datetimepicker2',
            'autocomplete': 'off',
            'data-min-date': min_datetime_flatpickr, # For Flatpickr initialization
            'data-max-date': max_datetime_flatpickr, # For Flatpickr initialization
            'data-min-time': min_time_flatpickr, # For Flatpickr initialization
            'data-max-time': max_time_flatpickr, # For Flatpickr initialization
            'placeholder': 'Select End Date and Time'
        })
        
        self.fields['department'].queryset = Department.objects.filter(is_active=True).order_by('name')
        selected_department_id = self.data.get('department') or self.initial.get('department')

        if not selected_department_id and self.user and hasattr(self.user, 'profile'):
            profile_department_code = (self.user.profile.department or '').strip()
            if profile_department_code:
                profile_department = Department.objects.filter(
                    code=profile_department_code,
                    is_active=True,
                ).first()
                if profile_department:
                    selected_department_id = profile_department.id
                    self.initial.setdefault('department', profile_department.id)

        try:
            selected_department_id = int(selected_department_id) if selected_department_id else None
        except (TypeError, ValueError):
            selected_department_id = None

        if selected_department_id:
            self.fields['semester'].queryset = Semester.objects.filter(
                department_id=selected_department_id,
                is_active=True
            ).order_by('number')
        else:
            self.fields['semester'].queryset = Semester.objects.none()

        if (
            not self.is_bound
            and selected_department_id
            and self.user
            and hasattr(self.user, 'profile')
        ):
            profile_semester_name = (self.user.profile.semester or '').strip()
            if profile_semester_name:
                profile_semester = Semester.objects.filter(
                    department_id=selected_department_id,
                    name=profile_semester_name,
                    is_active=True,
                ).first()
                if profile_semester:
                    self.initial.setdefault('semester', profile_semester.id)

        # Keep existing choice bindings while applying theme classes.
        self.fields['recurrence_pattern'].widget.attrs.update({'class': 'form-select'})
        self.fields['recurrence_count'].widget = forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 12})
        self.fields['is_recurring'].widget.attrs.update({'class': 'form-check-input'})
        self.fields['join_waitlist_if_conflict'].widget.attrs.update({'class': 'form-check-input'})

    class Meta:
        model = Booking
        fields = [
            'first_name', 'last_name', 'department', 'semester', 'id_number', 
            'start_time', 'end_time', # Now directly in Meta.fields
            'purpose', 'purpose_description'
        ]
        widgets = {
            # These are for other fields, start_time/end_time are overridden in __init__
            'first_name': forms.TextInput(attrs={'class': 'form-control'}),
            'last_name': forms.TextInput(attrs={'class': 'form-control'}),
            'id_number': forms.TextInput(attrs={'class': 'form-control'}),
            'purpose': forms.Select(attrs={'class': 'form-control'}), 
            'purpose_description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

    def clean_start_time(self):
        start_time = self.cleaned_data.get('start_time')
        if start_time:
            now = timezone.now()
            if start_time < now:
                raise forms.ValidationError("Bookings cannot be made for past dates or times.")
            max_date = now + timezone.timedelta(days=10)
            if start_time > max_date:
                raise forms.ValidationError("Bookings can only be made for time slots within the next 10 days.")
        return start_time

    def clean(self):
        cleaned_data = super().clean()
        
        selected_department = cleaned_data.get('department')
        selected_semester = cleaned_data.get('semester')

        if selected_department and selected_semester and selected_semester.department_id != selected_department.id:
            self.add_error('semester', 'Selected semester does not belong to the selected department.')

        start_time = cleaned_data.get("start_time")
        end_time = cleaned_data.get("end_time")

        if start_time and end_time:
            # Perform existing validations on combined datetimes
            
            if end_time <= start_time:
                raise forms.ValidationError("End time must be after start time.")
            
            # Duration validation (max 5 days)
            if end_time - start_time > timezone.timedelta(days=5):
                raise forms.ValidationError("Booking duration cannot exceed 5 days.")

            # Resource's available time validation
            if self.resource and self.resource.available_from and self.resource.available_to:
                # Compare time parts only
                if not (self.resource.available_from <= start_time.time() <= self.resource.available_to):
                    raise forms.ValidationError(
                        f"Start time must be within resource's available hours ({self.resource.available_from.strftime('%H:%M')} - {self.resource.available_to.strftime('%H:%M')})."
                    )
                if not (self.resource.available_from <= end_time.time() <= self.resource.available_to):
                    raise forms.ValidationError(
                        f"End time must be within resource's available hours ({self.resource.available_from.strftime('%H:%M')} - {self.resource.available_to.strftime('%H:%M')})."
                    )
            elif self.resource and (self.resource.available_from or self.resource.available_to):
                 # Handle cases where only one boundary is set for resource availability (optional)
                 pass # Or add a more specific validation here if needed

            if self.resource and has_blackout_overlap(self.resource, start_time, end_time):
                raise forms.ValidationError("Selected time falls inside a maintenance/blackout window for this resource.")

            is_recurring = cleaned_data.get('is_recurring')
            recurrence_pattern = cleaned_data.get('recurrence_pattern') or 'NONE'
            recurrence_count = cleaned_data.get('recurrence_count') or 1
            join_waitlist = cleaned_data.get('join_waitlist_if_conflict')

            if is_recurring and recurrence_pattern == 'NONE':
                self.add_error('recurrence_pattern', 'Select a repeat pattern when recurring is enabled.')

            if is_recurring and recurrence_count < 2:
                self.add_error('recurrence_count', 'Recurring bookings must have at least 2 occurrences.')

            if not is_recurring:
                cleaned_data['recurrence_pattern'] = 'NONE'
                cleaned_data['recurrence_count'] = 1

            # Overlap validation
            overlapping_bookings = Booking.objects.filter(
                resource=self.resource,
                status='APPROVED',
                start_time__lt=end_time,
                end_time__gt=start_time
            ).exclude(id=self.instance.id)

            if overlapping_bookings.exists():
                if join_waitlist:
                    cleaned_data['_has_overlap'] = True
                else:
                    raise forms.ValidationError(
                        f"The {self.resource.name} is already booked for this time slot. Enable waitlist to submit anyway."
                    )

        elif self.cleaned_data.get('is_recurring'):
            self.add_error('start_time', 'Start and end time are required for recurring bookings.')

        if selected_department:
            cleaned_data['department'] = selected_department.code
        if selected_semester:
            cleaned_data['semester'] = selected_semester.name
        else:
            cleaned_data['semester'] = ''
        
        return cleaned_data


class BookingEditForm(forms.ModelForm):
    join_waitlist_if_conflict = forms.BooleanField(required=False, initial=True)

    class Meta:
        model = Booking
        fields = ['start_time', 'end_time', 'purpose', 'purpose_description']
        widgets = {
            'start_time': forms.TextInput(attrs={'class': 'form-control flatpickr-input', 'id': 'datetimepicker1'}),
            'end_time': forms.TextInput(attrs={'class': 'form-control flatpickr-input', 'id': 'datetimepicker2'}),
            'purpose': forms.Select(attrs={'class': 'form-control'}),
            'purpose_description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        self.resource = kwargs.pop('resource', None)
        super().__init__(*args, **kwargs)
        now = timezone.now()
        ten_days_later = now + timezone.timedelta(days=10)
        min_datetime_flatpickr = now.strftime('%Y-%m-%d %H:%M')
        max_datetime_flatpickr = ten_days_later.strftime('%Y-%m-%d %H:%M')

        min_time_flatpickr = None
        max_time_flatpickr = None
        if self.resource:
            if self.resource.available_from:
                min_time_flatpickr = self.resource.available_from.strftime('%H:%M')
            if self.resource.available_to:
                max_time_flatpickr = self.resource.available_to.strftime('%H:%M')

        self.fields['start_time'].widget.attrs.update({
            'autocomplete': 'off',
            'data-min-date': min_datetime_flatpickr,
            'data-max-date': max_datetime_flatpickr,
            'data-min-time': min_time_flatpickr,
            'data-max-time': max_time_flatpickr,
            'placeholder': 'Select Start Date and Time',
        })
        self.fields['end_time'].widget.attrs.update({
            'autocomplete': 'off',
            'data-min-date': min_datetime_flatpickr,
            'data-max-date': max_datetime_flatpickr,
            'data-min-time': min_time_flatpickr,
            'data-max-time': max_time_flatpickr,
            'placeholder': 'Select End Date and Time',
        })
        self.fields['join_waitlist_if_conflict'].widget.attrs.update({'class': 'form-check-input'})

    def clean(self):
        cleaned_data = super().clean()
        start_time = cleaned_data.get('start_time')
        end_time = cleaned_data.get('end_time')
        join_waitlist = cleaned_data.get('join_waitlist_if_conflict')

        if not start_time or not end_time:
            return cleaned_data

        if end_time <= start_time:
            raise forms.ValidationError("End time must be after start time.")

        if start_time < timezone.now():
            raise forms.ValidationError("Bookings cannot be moved to a past time.")

        if end_time - start_time > timezone.timedelta(days=5):
            raise forms.ValidationError("Booking duration cannot exceed 5 days.")

        if self.resource and self.resource.available_from and self.resource.available_to:
            if not (self.resource.available_from <= start_time.time() <= self.resource.available_to):
                raise forms.ValidationError(
                    f"Start time must be within resource availability ({self.resource.available_from:%H:%M} - {self.resource.available_to:%H:%M})."
                )
            if not (self.resource.available_from <= end_time.time() <= self.resource.available_to):
                raise forms.ValidationError(
                    f"End time must be within resource availability ({self.resource.available_from:%H:%M} - {self.resource.available_to:%H:%M})."
                )

        if self.resource and has_blackout_overlap(self.resource, start_time, end_time):
            raise forms.ValidationError("Selected time falls inside a maintenance/blackout window for this resource.")

        overlaps = Booking.objects.filter(
            resource=self.resource,
            status='APPROVED',
            start_time__lt=end_time,
            end_time__gt=start_time,
        ).exclude(id=self.instance.id)
        if overlaps.exists() and not join_waitlist:
            raise forms.ValidationError(
                f"The {self.resource.name} is already booked for this slot. Enable waitlist to submit anyway."
            )

        return cleaned_data

class ResourceForm(forms.ModelForm):
    resource_type = forms.ChoiceField(
        choices=Resource.RESOURCE_TYPES,
        widget=forms.Select(attrs={'class': 'form-select'})
    )
    class Meta:
        model = Resource
        fields = ['name', 'description', 'resource_type', 'capacity', 'location', 'available_from', 'available_to', 'has_av_equipment', 'is_active', 'image1', 'image2', 'image3', 'image4']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'capacity': forms.NumberInput(attrs={'class': 'form-control'}),
            'location': forms.TextInput(attrs={'class': 'form-control'}),
            'available_from': forms.TextInput(attrs={'class': 'form-control flatpickr-time-picker'}), # Changed to TextInput
            'available_to': forms.TextInput(attrs={'class': 'form-control flatpickr-time-picker'}), # Changed to TextInput
            'has_av_equipment': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'image1': forms.FileInput(attrs={'class': 'form-control'}),
            'image2': forms.FileInput(attrs={'class': 'form-control'}),
            'image3': forms.FileInput(attrs={'class': 'form-control'}),
            'image4': forms.FileInput(attrs={'class': 'form-control'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        available_from = cleaned_data.get('available_from')
        available_to = cleaned_data.get('available_to')
        capacity = cleaned_data.get('capacity')

        if available_from and available_to and available_from >= available_to:
            self.add_error('available_to', "Available To time must be later than Available From time.")

        if capacity is not None and capacity <= 0:
            self.add_error('capacity', "Capacity must be a positive number.")
            
        return cleaned_data


class ResourceBlackoutForm(forms.ModelForm):
    class Meta:
        model = ResourceBlackout
        fields = ['resource', 'start_time', 'end_time', 'reason', 'is_active']
        widgets = {
            'resource': forms.Select(attrs={'class': 'form-select'}),
            'start_time': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'end_time': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'reason': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        start_time = cleaned_data.get('start_time')
        end_time = cleaned_data.get('end_time')
        if start_time and end_time and end_time <= start_time:
            self.add_error('end_time', "End time must be later than start time.")
        return cleaned_data


class BookingPolicyForm(forms.ModelForm):
    class Meta:
        model = BookingPolicy
        fields = [
            'label',
            'user_daily_limit',
            'user_weekly_limit',
            'department_daily_limit',
            'department_weekly_limit',
            'auto_approve_duration_hours',
            'checkin_grace_minutes',
            'no_show_grace_minutes',
            'enable_priority_preemption',
        ]
        widgets = {
            'label': forms.TextInput(attrs={'class': 'form-control'}),
            'user_daily_limit': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'user_weekly_limit': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'department_daily_limit': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'department_weekly_limit': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'auto_approve_duration_hours': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'checkin_grace_minutes': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'no_show_grace_minutes': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'enable_priority_preemption': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        user_daily = cleaned_data.get('user_daily_limit') or 0
        user_weekly = cleaned_data.get('user_weekly_limit') or 0
        dept_daily = cleaned_data.get('department_daily_limit') or 0
        dept_weekly = cleaned_data.get('department_weekly_limit') or 0

        if user_weekly and user_daily and user_weekly < user_daily:
            self.add_error('user_weekly_limit', "Weekly user limit must be at least the daily user limit.")
        if dept_weekly and dept_daily and dept_weekly < dept_daily:
            self.add_error('department_weekly_limit', "Weekly department limit must be at least the daily department limit.")
        return cleaned_data
