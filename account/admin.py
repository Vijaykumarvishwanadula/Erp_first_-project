from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import (
    CustomUser,
    BiometricCSVImport,
    CoordinatorTaskAssignment,
    LeaveAuditLog,
    LeaveRequest,
    ProjectionDomain,
    ProjectionSubtask,
    ProjectionTask,
    TimesheetRecord,
    TimesheetAuditLog,
    WeeklyProjectionEntry,
    WeeklyProjectionSubmission,
    WorkWeek,
)

class CustomUserAdmin(UserAdmin):
    model = CustomUser
    list_display = ['username', 'email', 'role', 'employee_name', 'is_staff']
    fieldsets = UserAdmin.fieldsets + (
        ('Role Information', {'fields': ('role', 'empcode', 'employee_name', 'coordinator_email', 'coordinator_name')}),
    )

admin.site.register(CustomUser, CustomUserAdmin)


@admin.register(WorkWeek)
class WorkWeekAdmin(admin.ModelAdmin):
    list_display = ['number', 'name', 'is_active']
    list_filter = ['is_active']
    search_fields = ['name']


@admin.register(ProjectionDomain)
class ProjectionDomainAdmin(admin.ModelAdmin):
    search_fields = ['name']


@admin.register(ProjectionTask)
class ProjectionTaskAdmin(admin.ModelAdmin):
    list_display = ['name', 'domain']
    list_filter = ['domain']
    search_fields = ['name', 'domain__name']


@admin.register(ProjectionSubtask)
class ProjectionSubtaskAdmin(admin.ModelAdmin):
    list_display = ['name', 'task']
    list_filter = ['task__domain']
    search_fields = ['name', 'task__name', 'task__domain__name']


@admin.register(WeeklyProjectionEntry)
class WeeklyProjectionEntryAdmin(admin.ModelAdmin):
    list_display = [
        'user',
        'week',
        'day',
        'domain',
        'task',
        'subtask',
        'hours',
        'coordinator_percentage',
        'review_status',
    ]
    list_filter = ['week', 'day', 'domain', 'review_status']
    search_fields = ['user__username', 'user__email', 'task__name', 'subtask__name']


@admin.register(WeeklyProjectionSubmission)
class WeeklyProjectionSubmissionAdmin(admin.ModelAdmin):
    list_display = ['user', 'week', 'status', 'submitted_at']
    list_filter = ['status', 'week']
    search_fields = ['user__username', 'user__email', 'user__employee_name']


@admin.register(CoordinatorTaskAssignment)
class CoordinatorTaskAssignmentAdmin(admin.ModelAdmin):
    list_display = ['domain', 'task', 'coordinator', 'updated_at']
    list_filter = ['domain', 'coordinator']
    search_fields = [
        'domain__name',
        'task__name',
        'coordinator__username',
        'coordinator__email',
        'coordinator__employee_name',
    ]


@admin.register(BiometricCSVImport)
class BiometricCSVImportAdmin(admin.ModelAdmin):
    list_display = ['original_filename', 'uploaded_by', 'uploaded_at', 'imported_count']
    list_filter = ['uploaded_at']
    search_fields = ['original_filename', 'uploaded_by__username', 'uploaded_by__email']


@admin.register(TimesheetRecord)
class TimesheetRecordAdmin(admin.ModelAdmin):
    list_display = ['user', 'date', 'check_in', 'check_out', 'total_hours', 'status', 'edited_by', 'approved_by', 'rejected_by']
    list_filter = ['date', 'status']
    search_fields = ['user__username', 'user__email', 'user__employee_name', 'employee_email', 'empcode']
    readonly_fields = ['created_at', 'updated_at']


@admin.register(TimesheetAuditLog)
class TimesheetAuditLogAdmin(admin.ModelAdmin):
    list_display = ['timesheet', 'action', 'action_by', 'action_timestamp']
    list_filter = ['action', 'action_timestamp']
    search_fields = ['timesheet__user__employee_name', 'timesheet__user__email', 'action_by__employee_name', 'action_by__email']


@admin.register(LeaveRequest)
class LeaveRequestAdmin(admin.ModelAdmin):
    list_display = ['user', 'leave_date', 'leave_to_date', 'leave_type', 'leave_duration', 'status', 'manager_approved_by', 'hr_approved_by']
    list_filter = ['status', 'leave_type', 'leave_date']
    search_fields = ['user__username', 'user__email', 'user__employee_name', 'leave_reason', 'manager_remarks', 'hr_remarks']


@admin.register(LeaveAuditLog)
class LeaveAuditLogAdmin(admin.ModelAdmin):
    list_display = ['leave_request', 'action', 'previous_status', 'new_status', 'action_by', 'action_timestamp']
    list_filter = ['action', 'action_timestamp']
    search_fields = ['leave_request__user__employee_name', 'leave_request__user__email', 'action_by__employee_name', 'remarks']

