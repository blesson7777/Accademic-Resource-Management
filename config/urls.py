from django.conf import settings
from django.conf.urls.static import static
from django.urls import path, include
from django.contrib.auth import views as auth_views
from django.views.static import serve

from core.forms import LoginForm # New import
from core import views, admin_views

urlpatterns = [
    path('admin/', admin_views.admin_home, name='admin_entry'),
    path('booking/', include('booking.urls')),
    path('register/', views.register, name='register'),
    path('api/semesters/', views.semesters_by_department, name='semesters_by_department'),
    path('login/', auth_views.LoginView.as_view(template_name='users/login.html', form_class=LoginForm), name='login'),
    path('forgot-password/', views.forgot_password, name='forgot_password'),
    path('verify-password-otp/', views.verify_password_otp, name='verify_password_otp'),
    path('reset-password/', views.reset_password_otp, name='reset_password_otp'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('login_redirect/', views.login_redirect, name='login_redirect'),

    path('profile/', views.profile, name='profile'),
    path('profile/edit/', views.edit_profile, name='edit_profile'),
    path('profile/notification-preferences/', views.notification_preferences, name='notification_preferences'),
    path('profile/api-token/', views.api_token_management, name='api_token_management'),
    path('delete_account/', views.delete_account, name='delete_account'),
    path('notifications/', views.notifications, name='notifications'),
    path('notifications/<int:notification_id>/read/', views.mark_notification_read, name='mark_notification_read'),
    path('clear_notifications/', views.clear_notifications, name='clear_notifications'),
    path('delete_notifications/', views.delete_notifications, name='delete_notifications'),
    path('api/docs/', views.api_docs, name='api_docs'),
    path('', views.dashboard, name='dashboard'),

    # Admin URLs
    path('admin_home/', admin_views.admin_home, name='admin_home'),
    path('ongoing_bookings/', admin_views.ongoing_bookings, name='ongoing_bookings'),
    path('all_approved_bookings/', admin_views.all_approved_bookings, name='all_approved_bookings'),
    path('manage_users/', admin_views.manage_users, name='manage_users'),
    path('manage_users/<int:user_id>/edit/', admin_views.edit_user, name='admin_edit_user'),
    path('pending_requests/', admin_views.pending_requests, name='pending_requests'),
    path('manage_departments/', admin_views.manage_departments, name='manage_departments'),
    path('manage_departments/add/', admin_views.add_department, name='add_department'),
    path('manage_departments/<int:department_id>/edit/', admin_views.edit_department, name='edit_department'),
    path('manage_departments/<int:department_id>/toggle/', admin_views.toggle_department_status, name='toggle_department_status'),
    path('manage_resources/', admin_views.manage_resources, name='manage_resources'),
    path('manage_blackouts/', admin_views.manage_blackouts, name='manage_blackouts'),
    path('blackouts/<int:blackout_id>/toggle/', admin_views.toggle_blackout_status, name='toggle_blackout_status'),
    path('blackouts/<int:blackout_id>/delete/', admin_views.delete_blackout, name='delete_blackout'),
    path('add_resource/', admin_views.add_resource, name='add_resource'),
    path('edit_resource/<int:resource_id>/', admin_views.edit_resource, name='edit_resource'),
    path('delete_resource/<int:resource_id>/', admin_views.delete_resource, name='delete_resource'),
    path('manage_requests/', admin_views.manage_requests, name='manage_requests'),
    path('update_booking_status/<int:booking_id>/<str:action>/', admin_views.update_booking_status, name='update_booking_status'),
    path('cancel_booking/<int:booking_id>/', admin_views.cancel_booking, name='cancel_booking'),
    path('cancel_booking_series/<str:group_id>/', admin_views.cancel_recurring_series_admin, name='cancel_booking_series_admin'),
    path('mark-no-shows/', admin_views.mark_no_shows_view, name='mark_no_shows'),
    path('checkin-scanner/', admin_views.checkin_scanner, name='checkin_scanner'),
    path('checkin-scanner/data/', admin_views.checkin_scanner_data, name='checkin_scanner_data'),
    path('checkin-action/', admin_views.process_checkin_action, name='process_checkin_action'),
    path('booking-policy/', admin_views.booking_policy, name='booking_policy'),
    path('reports/', admin_views.reports_dashboard, name='reports_dashboard'),
    path('audit-logs/', admin_views.audit_logs, name='audit_logs'),
    path('export/all-bookings.csv', admin_views.export_all_bookings_csv, name='export_all_bookings_csv'),
    path('simulate_conflicts/', admin_views.simulate_conflicts, name='simulate_conflicts'),

    # User Management URLs
    path('approve_user/<int:user_id>/', admin_views.approve_user, name='approve_user'),
    path('reject_user/<int:user_id>/', admin_views.reject_user, name='reject_user'),
    path('ban_user/<int:user_id>/', admin_views.ban_user, name='ban_user'),
    path('blocked_users/', views.blocked_users, name='blocked_users'),
    path('deleted_users/', views.deleted_users, name='deleted_users'),
    path('unban_user/<int:user_id>/', views.unban_user, name='unban_user'),
    path('restore_user/<int:user_id>/', views.restore_user, name='restore_user'),
    path('cancelled_requests/', views.cancelled_requests, name='cancelled_requests'),
    # Favicon
    path('favicon.ico', serve, {'path': 'favicon.ico', 'document_root': settings.STATICFILES_DIRS[0]}),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
