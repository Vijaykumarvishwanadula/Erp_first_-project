from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def reset_timesheet_statuses(apps, schema_editor):
    TimesheetRecord = apps.get_model('account', 'TimesheetRecord')
    TimesheetRecord.objects.exclude(status__in=['pending', 'approved', 'rejected']).update(status='pending')


class Migration(migrations.Migration):

    dependencies = [
        ('account', '0013_timesheet_biometric'),
    ]

    operations = [
        migrations.AddField(
            model_name='timesheetrecord',
            name='edited_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='edited_timesheet_records', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AlterField(
            model_name='timesheetrecord',
            name='status',
            field=models.CharField(choices=[('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected')], default='pending', max_length=30),
        ),
        migrations.RunPython(reset_timesheet_statuses, migrations.RunPython.noop),
    ]
