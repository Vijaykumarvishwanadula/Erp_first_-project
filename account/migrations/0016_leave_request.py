from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('account', '0015_timesheet_audit_fields'),
    ]

    operations = [
        migrations.CreateModel(
            name='LeaveRequest',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('leave_date', models.DateField()),
                ('leave_type', models.CharField(choices=[('casual', 'Casual Leave'), ('sick', 'Sick Leave'), ('earned', 'Earned Leave'), ('lop', 'Loss of Pay')], max_length=30)),
                ('leave_reason', models.TextField()),
                ('leave_duration', models.DecimalField(decimal_places=2, max_digits=4)),
                ('status', models.CharField(choices=[('pending_manager_approval', 'Pending Manager Approval'), ('manager_approved', 'Manager Approved'), ('manager_rejected', 'Manager Rejected'), ('pending_hr_approval', 'Pending HR Approval'), ('fully_approved', 'Fully Approved'), ('rejected', 'Rejected')], default='pending_manager_approval', max_length=40)),
                ('manager_action_at', models.DateTimeField(blank=True, null=True)),
                ('hr_action_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('hr_approved_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='hr_approved_leave_requests', to=settings.AUTH_USER_MODEL)),
                ('manager_approved_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='manager_approved_leave_requests', to=settings.AUTH_USER_MODEL)),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='leave_requests', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Leave Request',
                'verbose_name_plural': 'Leave Requests',
                'ordering': ['-created_at'],
            },
        ),
    ]
