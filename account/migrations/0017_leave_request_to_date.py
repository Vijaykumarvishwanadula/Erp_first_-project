from django.db import migrations, models


def copy_leave_from_to_date(apps, schema_editor):
    LeaveRequest = apps.get_model('account', 'LeaveRequest')
    for leave_request in LeaveRequest.objects.filter(leave_to_date__isnull=True):
        leave_request.leave_to_date = leave_request.leave_date
        leave_request.save(update_fields=['leave_to_date'])


class Migration(migrations.Migration):

    dependencies = [
        ('account', '0016_leave_request'),
    ]

    operations = [
        migrations.AddField(
            model_name='leaverequest',
            name='leave_to_date',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.RunPython(copy_leave_from_to_date, migrations.RunPython.noop),
    ]
