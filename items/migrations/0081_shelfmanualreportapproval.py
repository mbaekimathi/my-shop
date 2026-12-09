# Generated manually — ShelfManualReportApproval

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('employees', '0020_employeeattendance_check_fields'),
        ('items', '0080_shelfmanualreportentry_opening'),
        ('shops', '0137_shopdaysession_till_edit_fields'),
    ]

    operations = [
        migrations.CreateModel(
            name='ShelfManualReportApproval',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('report_date', models.DateField(db_index=True)),
                ('sheet', models.CharField(default='purchases', max_length=12)),
                ('payload', models.JSONField(default=dict)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('approved_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='employees.employeeprofile')),
                ('requested_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='employees.employeeprofile')),
                ('shop', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='shelf_manual_report_approvals', to='shops.shop')),
            ],
            options={
                'ordering': ['-report_date', 'shop_id'],
            },
        ),
        migrations.AddConstraint(
            model_name='shelfmanualreportapproval',
            constraint=models.UniqueConstraint(fields=('shop', 'report_date', 'sheet'), name='uniq_shelf_manual_report_approval'),
        ),
    ]
