from django.db import migrations, models


def set_no_show_grace_to_ten_minutes(apps, schema_editor):
    BookingPolicy = apps.get_model('booking', 'BookingPolicy')
    BookingPolicy.objects.all().update(no_show_grace_minutes=10)


class Migration(migrations.Migration):

    dependencies = [
        ('booking', '0009_bookingpolicy_booking_check_in_token_and_more'),
    ]

    operations = [
        migrations.AlterField(
            model_name='bookingpolicy',
            name='no_show_grace_minutes',
            field=models.PositiveSmallIntegerField(default=10),
        ),
        migrations.RunPython(
            set_no_show_grace_to_ten_minutes,
            migrations.RunPython.noop,
        ),
    ]
