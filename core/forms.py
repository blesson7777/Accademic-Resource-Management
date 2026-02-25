from django import forms
from django.contrib.auth.models import User
from django.contrib.auth.forms import UserCreationForm, AuthenticationForm, SetPasswordForm
from django.core.cache import cache
from .models import Department, NotificationPreference, Profile, Semester
from django.db import transaction
from django.core.exceptions import ValidationError # Import ValidationError

class StudentRegisterForm(UserCreationForm):
    first_name = forms.CharField(max_length=30, required=True)
    last_name = forms.CharField(max_length=30, required=True)
    email = forms.EmailField(required=True)
    id_number = forms.CharField(max_length=20, required=True)
    department = forms.ModelChoiceField(
        queryset=Department.objects.none(),
        required=True,
        empty_label='--- Select Department ---',
        widget=forms.Select(attrs={'class': 'form-select form-control'})
    )
    semester = forms.ModelChoiceField(
        queryset=Semester.objects.none(),
        required=True,
        empty_label='--- Select Semester ---',
        widget=forms.Select(attrs={'class': 'form-select form-control'})
    )
    phone_number = forms.CharField(max_length=15, required=True)
    gender = forms.ChoiceField(
        choices=Profile.GENDER_CHOICES,
        widget=forms.RadioSelect,
        required=True
    )

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ('username', 'first_name', 'last_name', 'email',)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['department'].queryset = Department.objects.filter(is_active=True).order_by('name')
        selected_department_id = self.data.get('department')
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

        for field_name, field in self.fields.items():
            if field_name == 'gender':
                pass # Handled in template for better control over radio layout
            elif field_name == 'department':
                field.widget.attrs['class'] = 'form-select form-control' # Apply Bootstrap styles for select
            elif isinstance(field.widget, forms.widgets.CheckboxInput):
                field.widget.attrs['class'] = 'form-check-input'
            else:
                if 'class' not in field.widget.attrs:
                    field.widget.attrs['class'] = 'form-control'
                else:
                    field.widget.attrs['class'] += ' form-control'

    def clean_username(self):
        username = self.cleaned_data.get('username')
        try:
            user = User.objects.get(username=username)
            if hasattr(user, 'profile') and user.profile.is_banned:
                raise ValidationError("This account has been banned. Please contact the administrator.")
            raise ValidationError("A user with that username already exists.")
        except User.DoesNotExist:
            return username

    def clean_email(self):
        email = self.cleaned_data.get('email')
        user = User.objects.filter(email=email).first()
        if user:
            if hasattr(user, 'profile') and user.profile.is_banned:
                raise ValidationError("This account has been banned. Please contact the administrator.")
            raise ValidationError("A user with this email already exists.")
        return email

    def clean_id_number(self):
        id_number = self.cleaned_data.get('id_number')
        profile = Profile.objects.filter(id_number=id_number).first()
        if profile:
            if profile.is_banned:
                raise ValidationError("This account has been banned. Please contact the administrator.")
            raise ValidationError("This ID Number is already registered.")
        return id_number

    # Custom clean method for validation
    def clean(self):
        cleaned_data = super().clean()
        department = cleaned_data.get('department')
        semester = cleaned_data.get('semester')

        if department and semester and semester.department_id != department.id:
            self.add_error('semester', "Selected semester does not belong to the selected department.")
        return cleaned_data

    @transaction.atomic
    def save(self, commit=True):
        user = super().save(commit=False)
        user.is_active = False  # Deactivate account until approved
        user.first_name = self.cleaned_data.get('first_name')
        user.last_name = self.cleaned_data.get('last_name')
        user.email = self.cleaned_data.get('email')
        if commit:
            user.save()
            selected_department = self.cleaned_data.get('department')
            selected_semester = self.cleaned_data.get('semester')
            Profile.objects.create(
                user=user,
                role='STUDENT',
                id_number=self.cleaned_data.get('id_number'),
                department=selected_department.code if selected_department else '',
                semester=selected_semester.name if selected_semester else '',
                phone_number=self.cleaned_data.get('phone_number'),
                gender=self.cleaned_data.get('gender'),
            )
        return user

class FacultyRegisterForm(UserCreationForm):
    first_name = forms.CharField(max_length=30, required=True)
    last_name = forms.CharField(max_length=30, required=True)
    email = forms.EmailField(required=True)
    id_number = forms.CharField(max_length=20, required=True)
    department = forms.ModelChoiceField(
        queryset=Department.objects.none(),
        required=True,
        empty_label='--- Select Department ---',
        widget=forms.Select(attrs={'class': 'form-select form-control'})
    )
    phone_number = forms.CharField(max_length=15, required=True)
    gender = forms.ChoiceField(
        choices=Profile.GENDER_CHOICES,
        widget=forms.RadioSelect,
        required=True
    )

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ('username', 'first_name', 'last_name', 'email',)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['department'].queryset = Department.objects.filter(is_active=True).order_by('name')

        for field_name, field in self.fields.items():
            if field_name == 'gender':
                pass # Handled in template for better control over radio layout
            elif field_name == 'department':
                field.widget.attrs['class'] = 'form-select form-control' # Apply Bootstrap styles for select
            elif isinstance(field.widget, forms.widgets.CheckboxInput):
                field.widget.attrs['class'] = 'form-check-input'
            else:
                if 'class' not in field.widget.attrs:
                    field.widget.attrs['class'] = 'form-control'
                else:
                    field.widget.attrs['class'] += ' form-control'

    def clean_username(self):
        username = self.cleaned_data.get('username')
        try:
            user = User.objects.get(username=username)
            if hasattr(user, 'profile') and user.profile.is_banned:
                raise ValidationError("This account has been banned. Please contact the administrator.")
            raise ValidationError("A user with that username already exists.")
        except User.DoesNotExist:
            return username

    def clean_email(self):
        email = self.cleaned_data.get('email')
        user = User.objects.filter(email=email).first()
        if user:
            if hasattr(user, 'profile') and user.profile.is_banned:
                raise ValidationError("This account has been banned. Please contact the administrator.")
            raise ValidationError("A user with this email already exists.")
        return email

    def clean_id_number(self):
        id_number = self.cleaned_data.get('id_number')
        profile = Profile.objects.filter(id_number=id_number).first()
        if profile:
            if profile.is_banned:
                raise ValidationError("This account has been banned. Please contact the administrator.")
            raise ValidationError("This ID Number is already registered.")
        return id_number

    # Custom clean method for validation
    def clean(self):
        return super().clean()

    @transaction.atomic
    def save(self, commit=True):
        user = super().save(commit=False)
        user.is_active = False  # Deactivate account until approved
        user.first_name = self.cleaned_data.get('first_name')
        user.last_name = self.cleaned_data.get('last_name')
        user.email = self.cleaned_data.get('email')
        if commit:
            user.save()
            selected_department = self.cleaned_data.get('department')
            Profile.objects.create(
                user=user,
                role='STAFF',
                id_number=self.cleaned_data.get('id_number'),
                department=selected_department.code if selected_department else '',
                phone_number=self.cleaned_data.get('phone_number'),
                gender=self.cleaned_data.get('gender'),
            )
        return user

class CancellationForm(forms.Form):
    reason = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}), required=True, label="Reason for Cancellation")

# New LoginForm for custom styling
class LoginForm(AuthenticationForm):
    MAX_LOGIN_ATTEMPTS = 5
    LOCKOUT_SECONDS = 300

    username = forms.CharField(
        widget=forms.TextInput(attrs={'class': 'form-control'})
    )
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={'class': 'form-control'})
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Apply form-control to all visible fields if they are not already set
        for field_name, field in self.fields.items():
            if 'class' not in field.widget.attrs:
                field.widget.attrs['class'] = 'form-control'
            else:
                field.widget.attrs['class'] += ' form-control'

    def _get_attempt_key(self, username):
        request = getattr(self, 'request', None)
        ip_address = ''
        if request is not None:
            ip_address = request.META.get('REMOTE_ADDR', '')
        return f"login_attempts:{ip_address}:{(username or '').lower()}"

    def clean(self):
        username = self.cleaned_data.get('username')
        password = self.cleaned_data.get('password')
        resolved_user = None
        if username:
            # Allow login with case-insensitive username or registered email.
            resolved_user = User.objects.filter(username__iexact=username).first()
            if not resolved_user:
                resolved_user = User.objects.filter(email__iexact=username).first()
            if resolved_user:
                username = resolved_user.username
                self.cleaned_data['username'] = username

        attempt_key = self._get_attempt_key(username or self.cleaned_data.get('username'))
        attempts = cache.get(attempt_key, 0)

        if attempts >= self.MAX_LOGIN_ATTEMPTS:
            raise forms.ValidationError(
                "Too many failed login attempts. Please wait 5 minutes and try again.",
                code='rate_limited'
            )

        if username and password:
            try:
                user = resolved_user or User.objects.get(username=username)
                # Check password manually to verify identity before revealing inactive-state reason.
                if user.check_password(password) and not user.is_active:
                    if hasattr(user, 'profile') and user.profile.is_banned:
                        raise forms.ValidationError(
                            "This account has been banned. Please contact the administrator.",
                            code='banned'
                        )
                    raise forms.ValidationError(
                        "Your account is not active yet. Please wait for admin approval.",
                        code='inactive'
                    )
            except User.DoesNotExist:
                pass

        try:
            cleaned = super().clean()
        except forms.ValidationError:
            cache.set(attempt_key, attempts + 1, timeout=self.LOCKOUT_SECONDS)
            raise

        cache.delete(attempt_key)
        return cleaned


class PasswordResetRequestForm(forms.Form):
    email = forms.EmailField(
        max_length=254,
        widget=forms.EmailInput(attrs={'class': 'form-control'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field_name, field in self.fields.items():
            if 'class' not in field.widget.attrs:
                field.widget.attrs['class'] = 'form-control'
            elif 'form-control' not in field.widget.attrs['class']:
                field.widget.attrs['class'] += ' form-control'


class OTPVerificationForm(forms.Form):
    otp = forms.CharField(
        max_length=6,
        min_length=6,
        label='One-Time Password',
        widget=forms.TextInput(
            attrs={
                'class': 'form-control',
                'autocomplete': 'one-time-code',
                'inputmode': 'numeric',
                'maxlength': '6',
            }
        ),
    )

    def clean_otp(self):
        otp = (self.cleaned_data.get('otp') or '').strip()
        if not otp.isdigit():
            raise ValidationError("Enter a valid 6-digit OTP.")
        if len(otp) != 6:
            raise ValidationError("OTP must be exactly 6 digits.")
        return otp


class PasswordResetSetPasswordForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field_name, field in self.fields.items():
            if 'class' not in field.widget.attrs:
                field.widget.attrs['class'] = 'form-control'
            elif 'form-control' not in field.widget.attrs['class']:
                field.widget.attrs['class'] += ' form-control'


class ProfileUpdateForm(forms.Form):
    ROLE_EDIT_CHOICES = [
        ('STUDENT', 'Student'),
        ('STAFF', 'Staff'),
    ]

    first_name = forms.CharField(max_length=30, required=True)
    last_name = forms.CharField(max_length=30, required=True)
    email = forms.EmailField(required=True)
    id_number = forms.CharField(max_length=20, required=False)
    department = forms.ModelChoiceField(
        queryset=Department.objects.none(),
        required=False,
        empty_label='--- Select Department ---',
        widget=forms.Select(attrs={'class': 'form-select form-control'})
    )
    semester = forms.ModelChoiceField(
        queryset=Semester.objects.none(),
        required=False,
        empty_label='--- Select Semester ---',
        widget=forms.Select(attrs={'class': 'form-select form-control'})
    )
    phone_number = forms.CharField(max_length=15, required=False)
    gender = forms.ChoiceField(
        choices=Profile.GENDER_CHOICES,
        required=False,
        widget=forms.RadioSelect,
    )

    def __init__(self, *args, user, profile, allow_role_edit=False, **kwargs):
        self.user = user
        self.profile = profile
        self.allow_role_edit = allow_role_edit
        super().__init__(*args, **kwargs)

        if self.allow_role_edit:
            self.fields['role'] = forms.ChoiceField(
                choices=self.ROLE_EDIT_CHOICES,
                required=True,
                widget=forms.Select(attrs={'class': 'form-select form-control'})
            )

        current_department = None
        current_semester = None
        if self.profile and self.profile.department:
            current_department = Department.objects.filter(code=self.profile.department).first()
        if current_department and self.profile and self.profile.semester:
            current_semester = Semester.objects.filter(
                department=current_department,
                name=self.profile.semester
            ).first()

        department_queryset = Department.objects.filter(is_active=True)
        if current_department:
            department_queryset = (Department.objects.filter(id=current_department.id) | department_queryset).distinct()
        self.fields['department'].queryset = department_queryset.order_by('name')

        selected_department_id = self.data.get('department') if self.is_bound else (
            current_department.id if current_department else None
        )
        try:
            selected_department_id = int(selected_department_id) if selected_department_id else None
        except (TypeError, ValueError):
            selected_department_id = None

        semester_queryset = Semester.objects.none()
        if selected_department_id:
            semester_queryset = Semester.objects.filter(
                department_id=selected_department_id,
                is_active=True
            ).order_by('number')
        if current_semester:
            semester_queryset = (Semester.objects.filter(id=current_semester.id) | semester_queryset).distinct().order_by('number')
        self.fields['semester'].queryset = semester_queryset

        if not self.is_bound:
            self.initial.setdefault('first_name', self.user.first_name)
            self.initial.setdefault('last_name', self.user.last_name)
            self.initial.setdefault('email', self.user.email)
            self.initial.setdefault('id_number', self.profile.id_number if self.profile else '')
            self.initial.setdefault('department', current_department.id if current_department else '')
            self.initial.setdefault('semester', current_semester.id if current_semester else '')
            self.initial.setdefault('phone_number', self.profile.phone_number if self.profile else '')
            self.initial.setdefault('gender', self.profile.gender if self.profile else '')
            if self.allow_role_edit:
                role_value = self.profile.role if self.profile and self.profile.role in {'STUDENT', 'STAFF'} else 'STUDENT'
                self.initial.setdefault('role', role_value)

        if self.allow_role_edit:
            role_value = self.data.get('role') if self.is_bound else self.initial.get('role', 'STUDENT')
        else:
            role_value = self.profile.role if self.profile else 'STUDENT'
        role_value = role_value if role_value in {'STUDENT', 'STAFF', 'ADMIN'} else 'STUDENT'

        self.fields['department'].required = role_value in {'STUDENT', 'STAFF'}
        self.fields['semester'].required = role_value == 'STUDENT'

        for field_name, field in self.fields.items():
            if field_name == 'gender':
                continue
            if 'class' not in field.widget.attrs:
                field.widget.attrs['class'] = 'form-control'
            elif 'form-control' not in field.widget.attrs['class']:
                field.widget.attrs['class'] += ' form-control'

    def clean_email(self):
        email = self.cleaned_data.get('email')
        if User.objects.filter(email=email).exclude(id=self.user.id).exists():
            raise ValidationError("A user with this email already exists.")
        return email

    def clean_id_number(self):
        id_number = self.cleaned_data.get('id_number', '').strip()
        if not id_number:
            return id_number
        queryset = Profile.objects.filter(id_number=id_number)
        if self.profile and self.profile.id:
            queryset = queryset.exclude(id=self.profile.id)
        if queryset.exists():
            raise ValidationError("This ID Number is already registered.")
        return id_number

    def clean(self):
        cleaned_data = super().clean()
        department = cleaned_data.get('department')
        semester = cleaned_data.get('semester')

        role = cleaned_data.get('role') if self.allow_role_edit else (self.profile.role if self.profile else 'STUDENT')
        role = role if role in {'STUDENT', 'STAFF', 'ADMIN'} else 'STUDENT'

        if role in {'STUDENT', 'STAFF'} and not department:
            self.add_error('department', "Department is required.")
        if role == 'STUDENT' and not semester:
            self.add_error('semester', "Semester is required for students.")
        if semester and department and semester.department_id != department.id:
            self.add_error('semester', "Selected semester does not belong to the selected department.")
        if role != 'STUDENT':
            cleaned_data['semester'] = None
        return cleaned_data

    @transaction.atomic
    def save(self):
        self.user.first_name = self.cleaned_data.get('first_name')
        self.user.last_name = self.cleaned_data.get('last_name')
        self.user.email = self.cleaned_data.get('email')
        self.user.save(update_fields=['first_name', 'last_name', 'email'])

        if self.allow_role_edit:
            self.profile.role = self.cleaned_data.get('role', self.profile.role)

        department = self.cleaned_data.get('department')
        semester = self.cleaned_data.get('semester')

        self.profile.id_number = self.cleaned_data.get('id_number', '')
        self.profile.department = department.code if department else ''
        if self.profile.role == 'STUDENT' and semester:
            self.profile.semester = semester.name
        elif self.profile.role != 'STUDENT':
            self.profile.semester = ''
        self.profile.phone_number = self.cleaned_data.get('phone_number', '')
        self.profile.gender = self.cleaned_data.get('gender') or None
        self.profile.save()
        return self.user


class NotificationPreferenceForm(forms.ModelForm):
    class Meta:
        model = NotificationPreference
        fields = [
            'booking_submitted_in_app',
            'booking_submitted_email',
            'booking_status_in_app',
            'booking_status_email',
            'waitlist_in_app',
            'waitlist_email',
            'admin_alerts_in_app',
            'admin_alerts_email',
            'security_in_app',
            'security_email',
        ]
        widgets = {
            'booking_submitted_in_app': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'booking_submitted_email': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'booking_status_in_app': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'booking_status_email': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'waitlist_in_app': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'waitlist_email': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'admin_alerts_in_app': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'admin_alerts_email': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'security_in_app': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'security_email': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }


class DepartmentForm(forms.ModelForm):
    class Meta:
        model = Department
        fields = ['code', 'name', 'total_semesters', 'is_active']
        widgets = {
            'code': forms.TextInput(attrs={'class': 'form-control'}),
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'total_semesters': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def clean_total_semesters(self):
        total_semesters = self.cleaned_data.get('total_semesters')
        if total_semesters is None or total_semesters < 1:
            raise ValidationError("Total semesters must be at least 1.")
        return total_semesters
