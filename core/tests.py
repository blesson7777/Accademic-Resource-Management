from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase
from django.urls import reverse
import re

from core.models import Department, PasswordResetOTP, Profile


class ProfileEditFlowTests(TestCase):
    def setUp(self):
        self.department = Department.objects.create(
            code='CSE',
            name='Computer Science and Engineering',
            total_semesters=6,
            is_active=True,
        )
        self.semester = self.department.semesters.get(number=1)

        self.user = User.objects.create_user(
            username='student1',
            password='pass12345',
            email='student1@example.com',
            first_name='Student',
            last_name='One',
            is_active=True,
        )
        self.profile = Profile.objects.create(
            user=self.user,
            role='STUDENT',
            id_number='STU001',
            department=self.department.code,
            semester=self.semester.name,
            phone_number='1112223333',
            gender='M',
        )

    def test_user_can_edit_own_profile(self):
        new_department = Department.objects.create(
            code='ECE',
            name='Electronics and Communication Engineering',
            total_semesters=8,
            is_active=True,
        )
        new_semester = new_department.semesters.get(number=2)

        self.client.force_login(self.user)
        response = self.client.post(
            reverse('edit_profile'),
            {
                'first_name': 'Updated',
                'last_name': 'Student',
                'email': 'updated.student@example.com',
                'id_number': 'STU001',
                'department': str(new_department.id),
                'semester': str(new_semester.id),
                'phone_number': '9998887777',
                'gender': 'F',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, reverse('profile'))
        self.user.refresh_from_db()
        self.profile.refresh_from_db()
        self.assertEqual(self.user.first_name, 'Updated')
        self.assertEqual(self.user.email, 'updated.student@example.com')
        self.assertEqual(self.profile.department, 'ECE')
        self.assertEqual(self.profile.semester, 'S2')
        self.assertEqual(self.profile.phone_number, '9998887777')
        self.assertEqual(self.profile.gender, 'F')


class CustomAdminUiTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_user(
            username='admin',
            password='pass12345',
            is_staff=True,
            is_superuser=True,
            is_active=True,
        )
        self.user = User.objects.create_user(
            username='faculty1',
            password='pass12345',
            email='faculty1@example.com',
            first_name='Faculty',
            last_name='One',
            is_active=True,
        )

        self.department = Department.objects.create(
            code='ME',
            name='Mechanical Engineering',
            total_semesters=6,
            is_active=True,
        )
        self.semester = self.department.semesters.get(number=1)
        Profile.objects.create(
            user=self.user,
            role='STUDENT',
            id_number='FAC001',
            department=self.department.code,
            semester=self.semester.name,
            phone_number='1234567890',
            gender='M',
        )

    def test_admin_route_uses_custom_admin_home(self):
        self.client.force_login(self.admin_user)
        response = self.client.get(reverse('admin_entry'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Admin Dashboard")

    def test_admin_can_edit_user_via_custom_page(self):
        self.client.force_login(self.admin_user)
        response = self.client.post(
            reverse('admin_edit_user', args=[self.user.id]),
            {
                'role': 'STAFF',
                'first_name': 'Faculty',
                'last_name': 'Updated',
                'email': 'faculty.updated@example.com',
                'id_number': 'FAC001',
                'department': str(self.department.id),
                'semester': '',
                'phone_number': '0001112222',
                'gender': 'F',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, reverse('manage_users'))
        self.user.refresh_from_db()
        profile = self.user.profile
        self.assertEqual(self.user.last_name, 'Updated')
        self.assertEqual(self.user.email, 'faculty.updated@example.com')
        self.assertEqual(profile.role, 'STAFF')
        self.assertEqual(profile.semester, '')

    def test_admin_can_add_department_with_semester_sync(self):
        self.client.force_login(self.admin_user)
        response = self.client.post(
            reverse('add_department'),
            {
                'code': 'EEE',
                'name': 'Electrical and Electronics Engineering',
                'total_semesters': 8,
                'is_active': 'on',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, reverse('manage_departments'))
        department = Department.objects.get(code='EEE')
        self.assertEqual(department.total_semesters, 8)
        self.assertEqual(department.semesters.count(), 8)


class PasswordResetOTPFlowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='otpuser',
            password='oldpass12345',
            email='otpuser@example.com',
            is_active=True,
        )

    def _request_otp(self):
        response = self.client.post(
            reverse('forgot_password'),
            {'email': self.user.email},
        )
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, reverse('verify_password_otp'))

    def _extract_otp_from_email(self):
        self.assertEqual(len(mail.outbox), 1)
        body = mail.outbox[0].body
        match = re.search(r'OTP:\s*(\d{6})', body)
        self.assertIsNotNone(match)
        return match.group(1)

    def test_user_can_reset_password_using_otp(self):
        self._request_otp()
        otp_code = self._extract_otp_from_email()

        verify_response = self.client.post(
            reverse('verify_password_otp'),
            {'otp': otp_code},
        )
        self.assertEqual(verify_response.status_code, 302)
        self.assertRedirects(verify_response, reverse('reset_password_otp'))

        reset_response = self.client.post(
            reverse('reset_password_otp'),
            {
                'new_password1': 'NewPass98765!',
                'new_password2': 'NewPass98765!',
            },
        )
        self.assertEqual(reset_response.status_code, 302)
        self.assertRedirects(reset_response, reverse('login'))

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('NewPass98765!'))
        self.assertFalse(PasswordResetOTP.objects.filter(user=self.user, is_used=False).exists())

    def test_invalid_otp_increments_attempts(self):
        self._request_otp()

        response = self.client.post(
            reverse('verify_password_otp'),
            {'otp': '000000'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, reverse('verify_password_otp'))

        otp_record = PasswordResetOTP.objects.filter(user=self.user).latest('created_at')
        self.assertEqual(otp_record.attempts, 1)

    def test_unregistered_email_shows_error(self):
        response = self.client.post(
            reverse('forgot_password'),
            {'email': 'unknown@example.com'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No registered account found with that email address.")
        self.assertEqual(len(mail.outbox), 0)


class SemesterApiTests(TestCase):
    def test_semester_api_returns_ordered_semesters_for_department(self):
        department = Department.objects.create(
            code='IT',
            name='Information Technology',
            total_semesters=4,
            is_active=True,
        )

        response = self.client.get(reverse('semesters_by_department'), {'department_id': department.id})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual([item['name'] for item in payload['semesters']], ['S1', 'S2', 'S3', 'S4'])

    def test_semester_api_backfills_missing_semesters_for_existing_department(self):
        department = Department.objects.create(
            code='CE',
            name='Civil Engineering',
            total_semesters=3,
            is_active=True,
        )
        department.semesters.all().delete()
        self.assertEqual(department.semesters.count(), 0)

        response = self.client.get(reverse('semesters_by_department'), {'department_id': department.id})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(len(payload['semesters']), 3)
        self.assertEqual([item['name'] for item in payload['semesters']], ['S1', 'S2', 'S3'])


class LoginFlowTests(TestCase):
    def test_login_with_email_identifier(self):
        user = User.objects.create_user(
            username='LoginByEmailUser',
            password='StrongPass123!',
            email='login.by.email@example.com',
            is_active=True,
        )

        response = self.client.post(
            reverse('login'),
            {
                'username': 'login.by.email@example.com',
                'password': 'StrongPass123!',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.session.get('_auth_user_id'), str(user.id))

    def test_login_with_case_insensitive_username(self):
        user = User.objects.create_user(
            username='CaseSensitiveUser',
            password='StrongPass123!',
            email='case.user@example.com',
            is_active=True,
        )

        response = self.client.post(
            reverse('login'),
            {
                'username': 'casesensitiveuser',
                'password': 'StrongPass123!',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.session.get('_auth_user_id'), str(user.id))

    def test_inactive_user_shows_clear_message(self):
        user = User.objects.create_user(
            username='inactive_login_user',
            password='StrongPass123!',
            email='inactive.user@example.com',
            is_active=False,
        )
        Profile.objects.create(
            user=user,
            role='STUDENT',
            id_number='INACTIVE01',
            department='',
            semester='',
            phone_number='',
            gender='M',
            is_banned=False,
        )

        response = self.client.post(
            reverse('login'),
            {
                'username': 'inactive_login_user',
                'password': 'StrongPass123!',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Your account is not active yet. Please wait for admin approval.")
