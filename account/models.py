from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Sum
from django.contrib.auth.models import AbstractUser

STANDARD_WEEKLY_WORKING_HOURS = Decimal('45')
DAILY_WORKING_HOURS = Decimal('9')
WORKING_WEEKDAYS = {1, 2, 3, 4, 5}

class CustomUser(AbstractUser):
    ROLE_CHOICES = [
        ('employee', 'Employee'),
        ('manager', 'Manager'),
        ('coordinator', 'Coordinator'),
        ('hr', 'HR'),
        ('admin', 'Admin'),
    ]

    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='employee')
    empcode = models.CharField(max_length=50, blank=True)
    employee_name = models.CharField(max_length=255, blank=True)
    coordinator_email = models.EmailField(blank=True)
    coordinator_name = models.CharField(max_length=255, blank=True)
    profile_photo = models.ImageField(upload_to='profile_photos/', blank=True, null=True)

    class Meta:
        verbose_name = 'User'
        verbose_name_plural = 'Users'

    def __str__(self):
        return f"{self.email or self.username} ({self.role})"

    @property
    def formatted_empcode(self):
        empcode = str(self.empcode or '').strip()
        if not empcode or empcode.lower() == 'nan':
            return str(self.id).zfill(4)
        if empcode.endswith('.0'):
            empcode = empcode[:-2]
        if empcode.isdigit():
            return empcode.zfill(4)
        return empcode

    def save(self, *args, **kwargs):
        if self.is_superuser:
            self.role = 'admin'
        super().save(*args, **kwargs)


class WorkWeek(models.Model):
    number = models.PositiveSmallIntegerField(unique=True)
    name = models.CharField(max_length=20)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['number']
        verbose_name = 'Work Week'
        verbose_name_plural = 'Work Weeks'

    def __str__(self):
        return self.name


class ProjectionDomain(models.Model):
    name = models.CharField(max_length=150, unique=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'Projection Domain'
        verbose_name_plural = 'Projection Domains'

    def __str__(self):
        return self.name


class ProjectionTask(models.Model):
    domain = models.ForeignKey(ProjectionDomain, on_delete=models.CASCADE, related_name='tasks')
    name = models.CharField(max_length=255)

    class Meta:
        ordering = ['name']
        unique_together = ['domain', 'name']
        verbose_name = 'Projection Task'
        verbose_name_plural = 'Projection Tasks'

    def __str__(self):
        return self.name


class ProjectionSubtask(models.Model):
    task = models.ForeignKey(ProjectionTask, on_delete=models.CASCADE, related_name='subtasks')
    name = models.CharField(max_length=500)

    class Meta:
        ordering = ['name']
        unique_together = ['task', 'name']
        verbose_name = 'Projection Subtask'
        verbose_name_plural = 'Projection Subtasks'

    def __str__(self):
        return self.name


class WeeklyProjectionEntry(models.Model):
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('pending', 'Pending'),
    ]
    REVIEW_STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ]

    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='weekly_projection_entries')
    week = models.ForeignKey(WorkWeek, on_delete=models.CASCADE, related_name='projection_entries')
    day = models.CharField(max_length=50)
    domain = models.ForeignKey(ProjectionDomain, on_delete=models.PROTECT)
    task = models.ForeignKey(ProjectionTask, on_delete=models.PROTECT)
    subtask = models.ForeignKey(ProjectionSubtask, on_delete=models.PROTECT)
    hours = models.DecimalField(max_digits=5, decimal_places=2)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft')
    coordinator_percentage = models.DecimalField(max_digits=5, decimal_places=2, blank=True, null=True)
    review_status = models.CharField(max_length=20, choices=REVIEW_STATUS_CHOICES, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['day', 'created_at']
        verbose_name = 'Weekly Projection Entry'
        verbose_name_plural = 'Weekly Projection Entries'
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'week', 'day', 'task', 'subtask'],
                name='unique_weekly_projection_entry',
            ),
        ]

    def __str__(self):
        return f'{self.user} - {self.week} - {self.task}'

    def clean(self):
        super().clean()
        if self.task_id and self.subtask_id and self.subtask.task_id != self.task_id:
            raise ValidationError({'subtask': 'Select a valid subtask for the selected task.'})

        if not self.user_id or not self.week_id:
            return

        existing_hours = WeeklyProjectionEntry.objects.filter(
            user=self.user,
            week=self.week,
            day=self.day,
        ).exclude(pk=self.pk).aggregate(total=Sum('hours'))['total'] or 0

        if self.hours is not None and existing_hours + self.hours > 9:
            raise ValidationError({
                'hours': 'Total working hours for this day must not exceed 9 hours.'
            })

        existing_weekly_hours = WeeklyProjectionEntry.objects.filter(
            user=self.user,
            week=self.week,
        ).exclude(pk=self.pk).aggregate(total=Sum('hours'))['total'] or 0

        weekly_hour_limit = get_adjusted_weekly_hour_limit(self.user, self.week)
        if self.hours is not None and existing_weekly_hours + self.hours > weekly_hour_limit:
            raise ValidationError({
                'hours': f'Total working hours for this week must not exceed {weekly_hour_limit} hours.'
            })

        if self.coordinator_percentage is not None and not 0 <= self.coordinator_percentage <= 100:
            raise ValidationError({
                'coordinator_percentage': 'Percentage must be between 0 and 100.'
            })

        duplicate_exists = WeeklyProjectionEntry.objects.filter(
            user=self.user,
            week=self.week,
            day=self.day,
            task=self.task,
            subtask=self.subtask,
        ).exclude(pk=self.pk).exists()
        if duplicate_exists:
            raise ValidationError('This exact task entry already exists for the selected week/day.')


class WeeklyProjectionSubmission(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
    ]

    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='weekly_projection_submissions')
    week = models.ForeignKey(WorkWeek, on_delete=models.CASCADE, related_name='projection_submissions')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-submitted_at']
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'week'],
                name='unique_weekly_projection_submission',
            ),
        ]
        verbose_name = 'Weekly Projection Submission'
        verbose_name_plural = 'Weekly Projection Submissions'

    def clean(self):
        super().clean()
        if not self.user_id or not self.week_id:
            return

        if not WeeklyProjectionEntry.objects.filter(user=self.user, week=self.week).exists():
            raise ValidationError('Cannot submit an empty week.')

    def __str__(self):
        return f'{self.user} - {self.week} - {self.status}'


class CoordinatorTaskAssignment(models.Model):
    domain = models.ForeignKey(ProjectionDomain, on_delete=models.CASCADE, related_name='coordinator_assignments')
    task = models.ForeignKey(ProjectionTask, on_delete=models.CASCADE, related_name='coordinator_assignments')
    subtask = models.ForeignKey(ProjectionSubtask, on_delete=models.CASCADE, related_name='coordinator_assignments', blank=True, null=True)
    coordinator = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='task_assignments')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['domain__name', 'task__name']
        constraints = [
            models.UniqueConstraint(
                fields=['domain', 'task'],
                name='unique_coordinator_task_assignment',
            ),
        ]
        verbose_name = 'Coordinator Task Assignment'
        verbose_name_plural = 'Coordinator Task Assignments'

    def clean(self):
        super().clean()
        if self.task_id and self.domain_id and self.task.domain_id != self.domain_id:
            raise ValidationError({'task': 'Select a valid task for the selected domain.'})

        if self.coordinator_id and self.coordinator.role != 'coordinator':
            raise ValidationError({'coordinator': 'Assigned user must have coordinator role.'})

    def __str__(self):
        return f'{self.task} -> {self.coordinator}'


class BiometricCSVImport(models.Model):
    csv_file = models.FileField(upload_to='biometric_imports/')
    original_filename = models.CharField(max_length=255)
    uploaded_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, blank=True, null=True, related_name='biometric_imports')
    uploaded_at = models.DateTimeField(auto_now_add=True)
    imported_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-uploaded_at']
        verbose_name = 'Biometric CSV Import'
        verbose_name_plural = 'Biometric CSV Imports'

    def __str__(self):
        return f'{self.original_filename} ({self.uploaded_at:%Y-%m-%d %H:%M})'


class TimesheetRecord(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ]

    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='timesheet_records')
    employee_email = models.EmailField(blank=True)
    empcode = models.CharField(max_length=50, blank=True)
    date = models.DateField()
    check_in = models.TimeField(blank=True, null=True)
    check_out = models.TimeField(blank=True, null=True)
    total_hours = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    remarks = models.TextField(blank=True)
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='pending')
    import_batch = models.ForeignKey(BiometricCSVImport, on_delete=models.SET_NULL, blank=True, null=True, related_name='timesheet_records')
    edited_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, blank=True, null=True, related_name='edited_timesheet_records')
    approved_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, blank=True, null=True, related_name='approved_timesheet_records')
    rejected_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, blank=True, null=True, related_name='rejected_timesheet_records')
    action_timestamp = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date', 'check_in']
        constraints = [
            models.UniqueConstraint(fields=['user', 'date'], name='unique_user_timesheet_date'),
        ]
        verbose_name = 'Timesheet Record'
        verbose_name_plural = 'Timesheet Records'

    def __str__(self):
        return f'{self.user} - {self.date}'


class TimesheetAuditLog(models.Model):
    ACTION_CHOICES = [
        ('edited', 'Edited'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ]

    timesheet = models.ForeignKey(TimesheetRecord, on_delete=models.CASCADE, related_name='audit_logs')
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    action_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, blank=True, null=True, related_name='timesheet_audit_logs')
    action_timestamp = models.DateTimeField(auto_now_add=True)
    details = models.TextField(blank=True)

    class Meta:
        ordering = ['-action_timestamp']
        verbose_name = 'Timesheet Audit Log'
        verbose_name_plural = 'Timesheet Audit Logs'

    def __str__(self):
        return f'{self.timesheet} - {self.action}'


class LeaveRequest(models.Model):
    STATUS_CHOICES = [
        ('pending_manager_approval', 'Pending Manager Approval'),
        ('manager_approved', 'Manager Approved'),
        ('manager_rejected', 'Manager Rejected'),
        ('pending_hr_approval', 'Pending HR Approval'),
        ('fully_approved', 'Fully Approved'),
        ('rejected', 'Rejected'),
    ]
    LEAVE_TYPE_CHOICES = [
        ('casual', 'Casual Leave'),
        ('sick', 'Sick Leave'),
        ('earned', 'Earned Leave'),
        ('lop', 'Loss of Pay'),
    ]

    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='leave_requests')
    leave_date = models.DateField()
    leave_to_date = models.DateField(blank=True, null=True)
    leave_type = models.CharField(max_length=30, choices=LEAVE_TYPE_CHOICES)
    leave_reason = models.TextField()
    leave_duration = models.DecimalField(max_digits=4, decimal_places=2)
    status = models.CharField(max_length=40, choices=STATUS_CHOICES, default='pending_manager_approval')
    manager_approved_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, blank=True, null=True, related_name='manager_approved_leave_requests')
    manager_remarks = models.TextField(blank=True)
    manager_action_at = models.DateTimeField(blank=True, null=True)
    hr_approved_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, blank=True, null=True, related_name='hr_approved_leave_requests')
    hr_remarks = models.TextField(blank=True)
    hr_action_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Leave Request'
        verbose_name_plural = 'Leave Requests'

    def __str__(self):
        return f'{self.user} - {self.leave_date} - {self.status}'

    def clean(self):
        super().clean()
        if self.leave_date and self.leave_to_date and self.leave_to_date < self.leave_date:
            raise ValidationError({'leave_to_date': 'Leave to date cannot be before leave from date.'})
        if self.leave_duration is not None and (self.leave_duration <= 0 or self.leave_duration > 5):
            raise ValidationError({'leave_duration': 'Leave duration must be between 0.5 and 5 days.'})


class LeaveAuditLog(models.Model):
    ACTION_CHOICES = [
        ('requested', 'Requested'),
        ('manager_approved', 'Manager Approved'),
        ('manager_rejected', 'Manager Rejected'),
        ('hr_approved', 'HR Approved'),
        ('hr_rejected', 'HR Rejected'),
    ]

    leave_request = models.ForeignKey(LeaveRequest, on_delete=models.CASCADE, related_name='audit_logs')
    action = models.CharField(max_length=30, choices=ACTION_CHOICES)
    previous_status = models.CharField(max_length=40, blank=True)
    new_status = models.CharField(max_length=40)
    action_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, blank=True, null=True, related_name='leave_audit_logs')
    action_timestamp = models.DateTimeField(auto_now_add=True)
    remarks = models.TextField(blank=True)

    class Meta:
        ordering = ['-action_timestamp']
        verbose_name = 'Leave Audit Log'
        verbose_name_plural = 'Leave Audit Logs'

    def __str__(self):
        return f'{self.leave_request} - {self.action}'

    @property
    def previous_status_display(self):
        return dict(LeaveRequest.STATUS_CHOICES).get(self.previous_status, '-')

    @property
    def new_status_display(self):
        return dict(LeaveRequest.STATUS_CHOICES).get(self.new_status, self.new_status)


def get_approved_leave_days_for_week(user, week):
    if not user or not week:
        return Decimal('0')

    approved_leaves = LeaveRequest.objects.filter(
        user=user,
        status='fully_approved',
    )
    leave_days = Decimal('0')

    for leave_request in approved_leaves:
        leave_days_for_week = Decimal('0')
        current_date = leave_request.leave_date
        leave_to_date = leave_request.leave_to_date or leave_request.leave_date
        while current_date <= leave_to_date:
            if (
                current_date.isocalendar().week == week.number
                and current_date.isoweekday() in WORKING_WEEKDAYS
            ):
                leave_days_for_week += Decimal('1')
            current_date += timedelta(days=1)

        if leave_days_for_week:
            leave_days += min(leave_days_for_week, leave_request.leave_duration)

    return leave_days


def get_adjusted_weekly_hour_limit(user, week):
    approved_leave_days = get_approved_leave_days_for_week(user, week)
    adjusted_limit = STANDARD_WEEKLY_WORKING_HOURS - (approved_leave_days * DAILY_WORKING_HOURS)
    return max(adjusted_limit, Decimal('0'))
