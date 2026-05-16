from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('account', '0017_leave_request_to_date'),
    ]

    operations = [
        migrations.AddField(
            model_name='leaverequest',
            name='manager_remarks',
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name='leaverequest',
            name='hr_remarks',
            field=models.TextField(blank=True),
        ),
    ]
