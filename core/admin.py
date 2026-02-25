from django.contrib import admin
from django.contrib.auth.models import User
from django.contrib.auth.admin import UserAdmin
from .models import APIToken, AuditLog, Department, NotificationPreference, Semester, Profile, PasswordResetOTP

class CustomAdminSite(admin.AdminSite):
    def each_context(self, request):
        context = super().each_context(request)
        context['extra_css'] = ['admin/css/custom_admin.css']
        return context

custom_admin_site = CustomAdminSite(name='custom_admin')

class ProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'role', 'department', 'id_number')

class SemesterInline(admin.TabularInline):
    model = Semester
    extra = 0
    fields = ('number', 'name', 'is_active')
    readonly_fields = ('number', 'name')
    can_delete = False

class DepartmentAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'total_semesters', 'is_active')
    list_filter = ('is_active',)
    search_fields = ('code', 'name')
    inlines = [SemesterInline]

class SemesterAdmin(admin.ModelAdmin):
    list_display = ('department', 'number', 'name', 'is_active')
    list_filter = ('department', 'is_active')
    search_fields = ('department__code', 'department__name', 'name')

class PasswordResetOTPAdmin(admin.ModelAdmin):
    list_display = ('user', 'created_at', 'expires_at', 'attempts', 'is_used')
    list_filter = ('is_used', 'created_at', 'expires_at')
    search_fields = ('user__username', 'user__email')
    readonly_fields = ('created_at',)


class NotificationPreferenceAdmin(admin.ModelAdmin):
    list_display = ('user', 'updated_at')
    search_fields = ('user__username', 'user__email')


class APITokenAdmin(admin.ModelAdmin):
    list_display = ('user', 'created_at', 'last_used_at')
    search_fields = ('user__username', 'user__email')
    readonly_fields = ('created_at', 'last_used_at')


class AuditLogAdmin(admin.ModelAdmin):
    list_display = ('action', 'actor', 'object_type', 'object_id', 'created_at')
    search_fields = ('action', 'actor__username', 'object_type', 'object_id', 'details')
    readonly_fields = ('created_at',)

custom_admin_site.register(Department, DepartmentAdmin)
custom_admin_site.register(Semester, SemesterAdmin)
custom_admin_site.register(Profile, ProfileAdmin)
custom_admin_site.register(PasswordResetOTP, PasswordResetOTPAdmin)
custom_admin_site.register(NotificationPreference, NotificationPreferenceAdmin)
custom_admin_site.register(APIToken, APITokenAdmin)
custom_admin_site.register(AuditLog, AuditLogAdmin)
custom_admin_site.register(User, UserAdmin)

# Unregister the Profile model from the default admin site if it was registered there
if admin.site.is_registered(Profile):
    admin.site.unregister(Profile)
