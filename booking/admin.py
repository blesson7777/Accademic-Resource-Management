from django.contrib import admin
from .models import Booking, BookingPolicy, Resource, ResourceBlackout

# Register the Resource model to make it visible in the Admin Panel
@admin.register(Resource)
class ResourceAdmin(admin.ModelAdmin):
    # list_display controls which columns are shown in the list view
    list_display = ('name', 'resource_type', 'capacity', 'has_av_equipment', 'is_active')
    
    # list_filter adds a sidebar to filter results by specific fields
    list_filter = ('resource_type', 'has_av_equipment', 'is_active')
    
    # search_fields adds a search box to find resources by name or location
    search_fields = ('name', 'location')

@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ('title', 'resource', 'user', 'start_time', 'end_time', 'status')
    list_filter = ('status', 'resource', 'start_time')
    search_fields = ('title', 'user__username') # user__username searches the related User table
    
    # Organize the detail view into sections
    fieldsets = (
        ('Event Details', {'fields': ('title', 'resource', 'user')}),
        ('Schedule', {'fields': ('start_time', 'end_time')}),
        ('Status', {'fields': ('status',)}),
    )


@admin.register(ResourceBlackout)
class ResourceBlackoutAdmin(admin.ModelAdmin):
    list_display = ('resource', 'start_time', 'end_time', 'is_active', 'created_by')
    list_filter = ('is_active', 'resource')
    search_fields = ('resource__name', 'reason')


@admin.register(BookingPolicy)
class BookingPolicyAdmin(admin.ModelAdmin):
    list_display = (
        'label',
        'user_daily_limit',
        'user_weekly_limit',
        'department_daily_limit',
        'department_weekly_limit',
        'updated_at',
    )
