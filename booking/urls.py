from django.urls import path
from . import views

urlpatterns = [
    path('resources/', views.resource_list, name='resource_list'),
    path('book/<int:resource_id>/', views.book_resource, name='book_resource'),
    path('resource/<int:resource_id>/availability/', views.resource_availability, name='resource_availability'),
    path('history/', views.booking_history, name='booking_history'),
    path('history/<int:booking_id>/edit/', views.edit_booking, name='edit_booking'),
    path('history/<int:booking_id>/cancel/', views.cancel_user_booking, name='cancel_user_booking'),
    path(
        'history/<int:booking_id>/maintenance/accept/',
        views.accept_maintenance_reschedule,
        name='accept_maintenance_reschedule',
    ),
    path(
        'history/<int:booking_id>/maintenance/decline/',
        views.decline_maintenance_reschedule,
        name='decline_maintenance_reschedule',
    ),
    path('recurring/', views.recurring_series, name='recurring_series'),
    path('recurring/<str:group_id>/pause/', views.pause_recurrence_series, name='pause_recurrence_series'),
    path('recurring/<str:group_id>/resume/', views.resume_recurrence_series, name='resume_recurrence_series'),
    path('recurring/<str:group_id>/cancel/', views.cancel_recurrence_series, name='cancel_recurrence_series'),
    path('recurring/occurrence/<int:booking_id>/cancel/', views.cancel_recurrence_occurrence, name='cancel_recurrence_occurrence'),
    path('booking/<int:booking_id>/qr/', views.booking_qr, name='booking_qr'),
    path('booking/<int:booking_id>/qr/resend-email/', views.resend_qr_slip_email, name='resend_qr_slip_email'),
    path('calendar/', views.calendar_view, name='booking_calendar'),
    path('calendar/day-details/', views.calendar_day_details, name='calendar_day_details'),
    path('bookings-feed/', views.bookings_feed, name='bookings_feed'),
    path('api/resources/', views.api_resources, name='api_resources'),
    path('api/bookings/', views.api_bookings, name='api_bookings'),
    path('export/my-bookings.ics', views.export_my_bookings_ics, name='export_my_bookings_ics'),
    path('export/my-bookings.csv', views.export_my_bookings_csv, name='export_my_bookings_csv'),
]
