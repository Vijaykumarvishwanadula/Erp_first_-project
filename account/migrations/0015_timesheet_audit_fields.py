from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('account', '0014_timesheet_approval_workflow'),
    ]

    operations = [
        migrations.AddField(
            model_name='timesheetrecord',
            name='action_timestamp',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='timesheetrecord',
            name='approved_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='approved_timesheet_records', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name='timesheetrecord',
            name='rejected_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='rejected_timesheet_records', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name='timesheetrecord',
            name='remarks',
            field=models.TextField(blank=True),
        ),
        migrations.CreateModel(
            name='TimesheetAuditLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('action', models.CharField(choices=[('edited', 'Edited'), ('approved', 'Approved'), ('rejected', 'Rejected')], max_length=20)),
                ('action_timestamp', models.DateTimeField(auto_now_add=True)),
                ('details', models.TextField(blank=True)),
                ('action_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='timesheet_audit_logs', to=settings.AUTH_USER_MODEL)),
                ('timesheet', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='audit_logs', to='account.timesheetrecord')),
            ],
            options={
                'verbose_name': 'Timesheet Audit Log',
                'verbose_name_plural': 'Timesheet Audit Logs',
                'ordering': ['-action_timestamp'],
            },
        ),
    ]
