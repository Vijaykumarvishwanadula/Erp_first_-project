import base64
import csv
import re
import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from io import TextIOWrapper

import pandas as pd
from django.shortcuts import render, redirect
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Sum
from django.contrib.auth import login, get_user_model, logout
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import JsonResponse
from django.utils import timezone

from .forms import LoginForm, WeeklyProjectionEntryForm
from .utils import (
    authenticate_hostinger,
    get_role_for_email,
    load_role_sheet,
    sync_users_from_role_sheet,
)
from .models import (
    BiometricCSVImport,
    CoordinatorTaskAssignment,
    LeaveAuditLog,
    LeaveRequest,
    ProjectionDomain,
    ProjectionSubtask,
    ProjectionTask,
    TimesheetAuditLog,
    TimesheetRecord,
    WeeklyProjectionEntry,
    WeeklyProjectionSubmission,
    WorkWeek,
    get_adjusted_weekly_hour_limit,
    get_approved_leave_days_for_week,
)

User = get_user_model()
ROLE_SHEET_PATH = settings.BASE_DIR / 'media' / 'role_files' / 'Role_Based_Sheet.xlsx'


def get_csv_value(row, *names):
    normalized = {
        normalize_column_name(key): value
        for key, value in row.items()
        if key
    }
    for name in names:
        value = normalized.get(normalize_column_name(name))
        if value not in [None, ''] and not pd.isna(value):
            return str(value).strip()
    return ''


def normalize_column_name(value):
    return re.sub(r'[^a-z0-9]+', '_', str(value).strip().lower()).strip('_')


def parse_csv_date(value):
    if isinstance(value, datetime):
        return value.date()
    if pd.notna(value) and hasattr(value, 'date') and not isinstance(value, str):
        return value.date()
    value = str(value).strip()
    for fmt in ['%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%m/%d/%Y']:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def parse_csv_time(value):
    if value in [None, '']:
        return None
    if pd.isna(value):
        return None
    if isinstance(value, time):
        return value
    if isinstance(value, datetime):
        return value.time().replace(microsecond=0)
    if isinstance(value, timedelta):
        total_seconds = int(value.total_seconds()) % 86400
        return (datetime.min + timedelta(seconds=total_seconds)).time()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value <= 0:
            return None
        if value < 1:
            total_seconds = int(round(value * 86400))
            return (datetime.min + timedelta(seconds=total_seconds)).time()
    value = str(value).strip()
    if value in ['--', '--:--', '-:-', 'nan']:
        return None
    try:
        numeric_value = float(value)
        if 0 < numeric_value < 1:
            total_seconds = int(round(numeric_value * 86400))
            return (datetime.min + timedelta(seconds=total_seconds)).time()
    except ValueError:
        pass
    for fmt in ['%H:%M:%S', '%H:%M', '%I:%M %p', '%I:%M:%S %p']:
        try:
            return datetime.strptime(value, fmt).time()
        except ValueError:
            continue
    return None


def parse_working_hours(value):
    if value in [None, ''] or pd.isna(value):
        return Decimal('0')
    if isinstance(value, datetime):
        return Decimal(value.hour) + (Decimal(value.minute) / Decimal('60'))
    if isinstance(value, time):
        return Decimal(value.hour) + (Decimal(value.minute) / Decimal('60'))
    if isinstance(value, timedelta):
        return Decimal(str(round(value.total_seconds() / 3600, 2)))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value < 1:
            return Decimal(str(round(value * 24, 2)))
        return Decimal(str(round(value, 2)))

    text = str(value).strip()
    if text in ['--', '--:--', '-:-', 'nan']:
        return Decimal('0')
    if ':' in text:
        parts = text.split(':')
        try:
            hours = Decimal(parts[0] or '0')
            minutes = Decimal(parts[1] or '0')
            return (hours + (minutes / Decimal('60'))).quantize(Decimal('0.01'))
        except (InvalidOperation, IndexError):
            return Decimal('0')
    try:
        decimal_value = Decimal(text)
        if 0 < decimal_value < 1:
            decimal_value *= Decimal('24')
        return decimal_value.quantize(Decimal('0.01'))
    except InvalidOperation:
        return Decimal('0')


def normalize_empcode(value):
    text = str(value).strip()
    if text.endswith('.0'):
        text = text[:-2]
    return text


def find_user_for_attendance(email, empcode, employee_name):
    if email:
        user = User.objects.filter(email__iexact=email).first() or User.objects.filter(username__iexact=email).first()
        if user:
            return user

    normalized_empcode = normalize_empcode(empcode)
    if normalized_empcode:
        without_leading_zero = normalized_empcode.lstrip('0') or normalized_empcode
        empcode_options = {
            normalized_empcode,
            without_leading_zero,
            f'{without_leading_zero}.0',
            normalized_empcode.zfill(4),
            normalized_empcode.zfill(5),
        }
        user = User.objects.filter(empcode__in=empcode_options).first()
        if user:
            return user

    if employee_name:
        return User.objects.filter(employee_name__iexact=employee_name).first()
    return None


def user_empcode_sort_key(user):
    empcode = normalize_empcode(user.empcode)
    try:
        return (0, int(empcode.lstrip('0') or '0'), user.employee_name or user.username)
    except ValueError:
        return (1, empcode, user.employee_name or user.username)


def timesheet_record_in_week(record, week):
    return bool(record and week and record.date.isocalendar().week == week.number)


def leave_request_in_week(leave_request, week):
    if not leave_request or not week:
        return False
    leave_to_date = leave_request.leave_to_date or leave_request.leave_date
    return (
        leave_request.leave_date.isocalendar().week == week.number
        or leave_to_date.isocalendar().week == week.number
    )


def count_working_days(start_date, end_date):
    if not start_date or not end_date or end_date < start_date:
        return Decimal('0')

    working_days = Decimal('0')
    current_date = start_date
    while current_date <= end_date:
        if current_date.isoweekday() in WORKING_WEEKDAYS:
            working_days += Decimal('1')
        current_date += timedelta(days=1)
    return working_days


def projection_day_sort_key(day):
    text = str(day or '').strip()
    parts = re.split(r'(\d+)', text.lower())
    return [int(part) if part.isdigit() else part for part in parts]


WEEKDAY_NAMES = {
    1: 'Monday',
    2: 'Tuesday',
    3: 'Wednesday',
    4: 'Thursday',
    5: 'Friday',
    6: 'Saturday',
    7: 'Sunday',
}
WORKING_WEEKDAYS = {1, 2, 3, 4, 5}


def next_work_week_number(week_number):
    return 1 if week_number >= 52 else week_number + 1


def is_projection_week_editable(selected_week, current_week_number, current_weekday):
    if not selected_week:
        return False

    return (
        selected_week.number == next_work_week_number(current_week_number)
        and current_weekday >= 2
    ) or (
        selected_week.number == current_week_number
        and current_weekday == 1
    )


def normalize_projection_day(day):
    return re.sub(r'[^a-z0-9]+', '', str(day or '').strip().lower())


def projection_day_aliases(weekday_number):
    weekday_name = WEEKDAY_NAMES.get(weekday_number, '')
    aliases = {
        str(weekday_number),
        f'day{weekday_number}',
        f'x{weekday_number}',
    }
    if weekday_name:
        aliases.add(weekday_name.lower())
        aliases.add(weekday_name[:3].lower())
    return aliases


def projection_day_matches_weekday(day, weekday_number):
    return normalize_projection_day(day) in projection_day_aliases(weekday_number)


def get_approved_leave_weekdays_for_week(user, week):
    if not user or not week:
        return set()

    weekdays = set()
    leave_requests = LeaveRequest.objects.filter(
        user=user,
        status='fully_approved',
    )
    for leave_request in leave_requests:
        current_date = leave_request.leave_date
        leave_to_date = leave_request.leave_to_date or leave_request.leave_date
        while current_date <= leave_to_date:
            if (
                current_date.isocalendar().week == week.number
                and current_date.isoweekday() in WORKING_WEEKDAYS
            ):
                weekdays.add(current_date.isoweekday())
            current_date += timedelta(days=1)

    return weekdays


def projection_day_is_approved_leave(user, week, day):
    return any(
        projection_day_matches_weekday(day, weekday)
        for weekday in get_approved_leave_weekdays_for_week(user, week)
    )


def build_projection_matrix(entries, hidden_weekdays=None):
    entries = list(entries)
    hidden_weekdays = hidden_weekdays or set()
    visible_entries = [
        entry for entry in entries
        if not any(projection_day_matches_weekday(entry.day, weekday) for weekday in hidden_weekdays)
    ]
    day_columns = sorted({entry.day for entry in visible_entries}, key=projection_day_sort_key)
    if not day_columns:
        day_columns = [
            f'Day {day_number}'
            for day_number in range(1, 6)
            if day_number not in hidden_weekdays
        ]

    grouped_rows = {}
    for entry in visible_entries:
        key = (entry.domain_id, entry.task_id, entry.subtask_id)
        if key not in grouped_rows:
            grouped_rows[key] = {
                'domain': entry.domain,
                'task': entry.task,
                'subtask': entry.subtask,
                'entries_by_day': {},
            }
        grouped_rows[key]['entries_by_day'][entry.day] = entry

    projection_rows = []
    for row in grouped_rows.values():
        row['cells'] = [
            {
                'day': day,
                'entry': row['entries_by_day'].get(day),
            }
            for day in day_columns
        ]
        projection_rows.append(row)

    return day_columns, projection_rows


def summarize_projection_review(entries):
    entries = list(entries)
    if not entries:
        return {
            'label': 'No Tasks',
            'badge_class': 'text-bg-secondary',
        }

    statuses = {entry.review_status for entry in entries}
    if statuses == {'approved'}:
        return {
            'label': 'Coordinator Approved',
            'badge_class': 'text-bg-success',
        }
    if 'rejected' in statuses:
        return {
            'label': 'Changes Requested',
            'badge_class': 'text-bg-danger',
        }
    return {
        'label': 'Pending Coordinator Review',
        'badge_class': 'text-bg-warning',
    }


def detect_report_date(raw_excel):
    for _, row in raw_excel.iterrows():
        for cell in row.tolist():
            if pd.isna(cell):
                continue
            parsed_date = parse_csv_date(cell)
            if parsed_date:
                return parsed_date

            match = re.search(r'(\d{1,2}[/-]\d{1,2}[/-]\d{4})', str(cell))
            if match:
                parsed_date = parse_csv_date(match.group(1))
                if parsed_date:
                    return parsed_date
    return None


def load_biometric_rows(import_batch):
    file_name = import_batch.original_filename.lower()
    if file_name.endswith('.csv'):
        rows = list(csv.DictReader(TextIOWrapper(import_batch.csv_file.open('rb'), encoding='utf-8-sig')))
        print('Biometric import detected columns:', list(rows[0].keys()) if rows else [])
        return rows, None

    excel_file = pd.ExcelFile(import_batch.csv_file.path)
    rows = []
    detected_columns = []
    report_date = None

    for sheet_name in excel_file.sheet_names:
        raw_excel = pd.read_excel(import_batch.csv_file.path, sheet_name=sheet_name, header=None)
        current_date = None
        header_columns = []

        for _, row in raw_excel.iterrows():
            row_values = row.tolist()
            row_text = ' '.join(str(cell) for cell in row_values if pd.notna(cell))
            date_match = re.search(r'Date\s*:\s*-?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4})', row_text, re.IGNORECASE)
            if date_match:
                current_date = parse_csv_date(date_match.group(1))
                report_date = report_date or current_date
                continue

            normalized_cells = [normalize_column_name(cell) for cell in row_values if pd.notna(cell)]
            if 'empcode' in normalized_cells and 'name' in normalized_cells:
                header_columns = [str(cell).strip() if pd.notna(cell) else '' for cell in row_values]
                detected_columns = detected_columns or [column for column in header_columns if column]
                continue

            if not header_columns or not current_date:
                continue

            row_data = {
                header_columns[index]: value
                for index, value in enumerate(row_values)
                if index < len(header_columns) and header_columns[index]
            }
            employee_name = get_csv_value(row_data, 'name', 'employee_name')
            empcode = get_csv_value(row_data, 'empcode', 'employee_id', 'emp_id', 'employee_code')
            if not employee_name or not empcode:
                continue
            row_data['date'] = current_date
            rows.append(row_data)

    print('Biometric import detected columns:', detected_columns)
    return rows, report_date


def import_biometric_csv(uploaded_file, uploaded_by):
    import_batch = BiometricCSVImport.objects.create(
        csv_file=uploaded_file,
        original_filename=uploaded_file.name,
        uploaded_by=uploaded_by,
    )
    imported_count = 0
    rows, report_date = load_biometric_rows(import_batch)

    for row_number, row in enumerate(rows, start=1):
        email = get_csv_value(row, 'email', 'employee_email', 'email_address').lower()
        empcode = normalize_empcode(get_csv_value(row, 'empcode', 'employee_id', 'emp_id', 'employee_code'))
        employee_name = get_csv_value(row, 'name', 'employee_name')
        record_date = parse_csv_date(get_csv_value(row, 'date', 'attendance_date', 'punch_date')) or report_date
        check_in = parse_csv_time(get_csv_value(row, 'check_in', 'checkin', 'in_time', 'check_in_time', 'intime'))
        check_out = parse_csv_time(get_csv_value(row, 'check_out', 'checkout', 'out_time', 'check_out_time', 'outtime'))
        total_hours = parse_working_hours(get_csv_value(row, 'work_ot', 'work+ot', 'total_working_hours'))
        attendance_status = get_csv_value(row, 'status', 'attendance_status').upper()
        remarks = get_csv_value(row, 'remark', 'remarks')

        if not employee_name:
            print(f'Biometric import skipped row {row_number}: employee name is empty.')
            continue
        if not record_date:
            print(f'Biometric import skipped row {row_number}: attendance date not found.')
            continue

        user = find_user_for_attendance(email, empcode, employee_name)
        if not user:
            print(f'Biometric import skipped row {row_number}: user not found for empcode={empcode}, name={employee_name}.')
            continue

        status = 'pending'

        if total_hours == 0 and check_in and check_out:
            check_in_dt = datetime.combine(record_date, check_in)
            check_out_dt = datetime.combine(record_date, check_out)
            total_hours = Decimal(str(round((check_out_dt - check_in_dt).total_seconds() / 3600, 2)))

        TimesheetRecord.objects.update_or_create(
            user=user,
            date=record_date,
            defaults={
                'employee_email': email or user.email,
                'empcode': empcode or user.empcode,
                'check_in': check_in,
                'check_out': check_out,
                'total_hours': total_hours,
                'status': status,
                'remarks': remarks,
                'import_batch': import_batch,
            },
        )
        imported_count += 1

    import_batch.imported_count = imported_count
    import_batch.save(update_fields=['imported_count'])
    print('Biometric import imported count:', imported_count)
    return import_batch


def login_page(request):
    form = LoginForm(request.POST or None)
    message = ''

    if request.method == 'POST' and form.is_valid():
        email = form.cleaned_data['email'].strip().lower()
        password = form.cleaned_data['password']

        if not authenticate_hostinger(email, password):
            message = 'Invalid email or password.'
        else:
            role_sheet = load_role_sheet(ROLE_SHEET_PATH)
            if role_sheet is None:
                message = 'Unable to open the role sheet. Check file permissions or close the file and try again.'
            else:
                sync_users_from_role_sheet(role_sheet, User)
                role = get_role_for_email(email, role_sheet)

                if not role:
                    message = 'No role assigned. Contact administrator.'
                else:
                    user, _ = User.objects.get_or_create(
                        username=email,
                        defaults={'email': email, 'role': role},
                    )
                    user.email = email
                    user.role = role
                    user.save()

                    user.backend = 'django.contrib.auth.backends.ModelBackend'
                    login(request, user)

                    request.session['role'] = role
                    request.session['user_email'] = email

                    return redirect('dashboard')

    return render(request, 'accounts/login.html', {'form': form, 'message': message})


@login_required
def dashboard(request):
    role = (request.user.role or '').lower()
    is_admin_user = request.user.is_staff or request.user.is_superuser or role == 'admin'
    dashboard_tabs = [
        {'label': 'Weekly Projection', 'key': 'weekly-projection'},
        {'label': 'Timesheet', 'key': 'timesheet'},
        {'label': 'Leaves', 'key': 'leaves'},
        {'label': 'Coordinator', 'key': 'coordinator'},
        {'label': 'Manager', 'key': 'manager'},
        {'label': 'HR', 'key': 'hr'},
        {'label': 'Admin', 'key': 'admin'},
    ]

    restricted_menu_roles = {
        'coordinator': 'coordinator',
        'manager': 'manager',
        'hr': 'hr',
        'admin': 'admin',
    }

    if request.method == 'POST' and request.POST.get('profile_photo_data'):
        image_data = request.POST['profile_photo_data']
        if image_data.startswith('data:image/png;base64,'):
            image_file = ContentFile(
                base64.b64decode(image_data.split(',', 1)[1]),
                name=f'profile-{request.user.id}-{uuid.uuid4().hex}.png',
            )
            request.user.profile_photo.save(image_file.name, image_file, save=True)
        return redirect('dashboard')

    selected_menu = request.GET.get('menu') or dashboard_tabs[0]['key']
    if selected_menu not in [tab['key'] for tab in dashboard_tabs]:
        selected_menu = dashboard_tabs[0]['key']

    required_role = restricted_menu_roles.get(selected_menu)
    can_access_selected_menu = (
        is_admin_user
        or required_role is None
        or role == required_role
    )
    if selected_menu == 'admin':
        can_access_selected_menu = is_admin_user

    work_weeks = WorkWeek.objects.filter(is_active=True).order_by('number')
    try:
        selected_week_number = int(request.GET.get('week', ''))
    except ValueError:
        selected_week_number = None

    today = timezone.localdate()
    current_week_number = today.isocalendar().week
    current_weekday = today.isoweekday()
    selected_week = work_weeks.filter(number=selected_week_number).first()
    if selected_week is None:
        selected_week = work_weeks.filter(number=current_week_number).first() or work_weeks.first()
    max_projection_week_number = next_work_week_number(current_week_number)
    projection_work_weeks = work_weeks.filter(number__lte=max_projection_week_number)
    if (
        selected_menu == 'weekly-projection'
        and selected_week
        and selected_week.number > max_projection_week_number
    ):
        fallback_week = work_weeks.filter(number=current_week_number).first() or projection_work_weeks.last() or work_weeks.first()
        if fallback_week:
            messages.error(request, 'Future weeks beyond next week are not accessible for task planning.')
            return redirect(f'{request.path}?menu=weekly-projection&week={fallback_week.number}')
    projection_week_is_editable = is_projection_week_editable(
        selected_week,
        current_week_number,
        current_weekday,
    )

    editing_entry = None
    try:
        editing_entry_id = int(request.GET.get('edit', ''))
    except ValueError:
        editing_entry_id = None

    if editing_entry_id and selected_week:
        editing_entry = WeeklyProjectionEntry.objects.filter(
            id=editing_entry_id,
            user=request.user,
            week=selected_week,
        ).first()
        if editing_entry and not projection_week_is_editable:
            messages.error(request, 'Weekly projection is editable from the previous week Tuesday through the selected week Monday.')
            return redirect(f'{request.path}?menu=weekly-projection&week={selected_week.number}')
        if editing_entry and editing_entry.review_status == 'approved':
            messages.error(request, 'Approved tasks cannot be edited or deleted.')
            return redirect(f'{request.path}?menu=weekly-projection&week={selected_week.number}')

    projection_form = WeeklyProjectionEntryForm()
    if editing_entry:
        projection_form = WeeklyProjectionEntryForm(instance=editing_entry)

    if (
        request.method == 'POST'
        and request.POST.get('delete_projection_task')
        and selected_week
        and selected_menu == 'weekly-projection'
        and can_access_selected_menu
    ):
        if not projection_week_is_editable:
            messages.error(request, 'Weekly projection is editable from the previous week Tuesday through the selected week Monday.')
            return redirect(f'{request.path}?menu=weekly-projection&week={selected_week.number}')

        entry_to_delete = WeeklyProjectionEntry.objects.filter(
            id=request.POST.get('entry_id'),
            user=request.user,
            week=selected_week,
        ).first()
        if entry_to_delete and entry_to_delete.review_status == 'approved':
            messages.error(request, 'Approved tasks cannot be edited or deleted.')
            return redirect(f'{request.path}?menu=weekly-projection&week={selected_week.number}')

        if entry_to_delete:
            entry_to_delete.delete()
        messages.success(request, 'Task entry deleted successfully.')
        return redirect(f'{request.path}?menu=weekly-projection&week={selected_week.number}')

    if (
        request.method == 'POST'
        and request.POST.get('update_projection_task')
        and selected_week
        and selected_menu == 'weekly-projection'
        and can_access_selected_menu
    ):
        if not projection_week_is_editable:
            messages.error(request, 'Weekly projection is editable from the previous week Tuesday through the selected week Monday.')
            return redirect(f'{request.path}?menu=weekly-projection&week={selected_week.number}')

        editing_entry = WeeklyProjectionEntry.objects.filter(
            id=request.POST.get('entry_id'),
            user=request.user,
            week=selected_week,
        ).first()
        if editing_entry:
            if editing_entry.review_status == 'approved':
                messages.error(request, 'Approved tasks cannot be edited or deleted.')
                return redirect(f'{request.path}?menu=weekly-projection&week={selected_week.number}')

            projection_form = WeeklyProjectionEntryForm(request.POST, instance=editing_entry)
            if projection_form.is_valid():
                projection_entry = projection_form.save(commit=False)
                projection_entry.user = request.user
                projection_entry.week = selected_week
                if projection_day_is_approved_leave(request.user, selected_week, projection_entry.day):
                    messages.error(request, 'This day has an approved leave and cannot be planned.')
                    return redirect(f'{request.path}?menu=weekly-projection&week={selected_week.number}')
                try:
                    projection_entry.full_clean()
                    projection_entry.save()
                except ValidationError as error:
                    projection_form.add_error(None, error)
                else:
                    messages.success(request, 'Task entry updated successfully.')
                    return redirect(f'{request.path}?menu=weekly-projection&week={selected_week.number}')

    if (
        request.method == 'POST'
        and request.POST.get('add_projection_task')
        and selected_week
        and selected_menu == 'weekly-projection'
        and can_access_selected_menu
    ):
        if not projection_week_is_editable:
            messages.error(request, 'Weekly projection is editable from the previous week Tuesday through the selected week Monday.')
            return redirect(f'{request.path}?menu=weekly-projection&week={selected_week.number}')

        projection_form = WeeklyProjectionEntryForm(request.POST)
        if projection_form.is_valid():
            projection_entry = projection_form.save(commit=False)
            projection_entry.user = request.user
            projection_entry.week = selected_week
            if projection_day_is_approved_leave(request.user, selected_week, projection_entry.day):
                messages.error(request, 'This day has an approved leave and cannot be planned.')
                return redirect(f'{request.path}?menu=weekly-projection&week={selected_week.number}')
            try:
                projection_entry.full_clean()
                projection_entry.save()
            except ValidationError as error:
                projection_form.add_error(None, error)
            else:
                messages.success(request, 'Task entry saved successfully.')
                return redirect(f'{request.path}?menu=weekly-projection&week={selected_week.number}')

    timesheet_records = TimesheetRecord.objects.none()
    timesheet_page = None
    timesheet_can_manage = role == 'manager'
    timesheet_show_employee_fields = is_admin_user or timesheet_can_manage
    timesheet_column_count = 5
    if timesheet_show_employee_fields:
        timesheet_column_count += 2
    if timesheet_can_manage:
        timesheet_column_count += 1
    timesheet_employees = User.objects.none()
    timesheet_editing_id = None
    timesheet_query = request.GET.get('ts_search', '').strip()
    timesheet_date = request.GET.get('ts_date', '').strip()
    timesheet_week = request.GET.get('ts_week', '').strip()
    timesheet_status = request.GET.get('ts_status', '').strip()
    timesheet_employee = request.GET.get('ts_employee', '').strip()
    try:
        timesheet_editing_id = int(request.GET.get('ts_edit', ''))
    except ValueError:
        timesheet_editing_id = None
    timesheet_redirect_url = f'{request.path}?menu=timesheet'
    if selected_week:
        timesheet_redirect_url = f'{timesheet_redirect_url}&week={selected_week.number}'

    if request.method == 'POST' and request.POST.get('timesheet_action') and selected_menu == 'timesheet':
        if not timesheet_can_manage:
            messages.error(request, 'Only managers can update timesheets.')
            return redirect(timesheet_redirect_url)

        timesheet_record = TimesheetRecord.objects.filter(
            id=request.POST.get('timesheet_id'),
            user__role='employee',
        ).first()
        if not timesheet_record:
            messages.error(request, 'Timesheet record not found.')
            return redirect(timesheet_redirect_url)

        action = request.POST.get('timesheet_action')
        action_time = timezone.now()
        if action in ['approved', 'rejected']:
            timesheet_record.status = action
            timesheet_record.action_timestamp = action_time
            if action == 'approved':
                timesheet_record.approved_by = request.user
                timesheet_record.rejected_by = None
            else:
                timesheet_record.rejected_by = request.user
                timesheet_record.approved_by = None
            timesheet_record.save(update_fields=['status', 'approved_by', 'rejected_by', 'action_timestamp', 'updated_at'])
            TimesheetAuditLog.objects.create(
                timesheet=timesheet_record,
                action=action,
                action_by=request.user,
                details=f'Status changed to {action}.',
            )
            messages.success(request, f'Timesheet {action} successfully.')
            return redirect(timesheet_redirect_url)

        if action == 'update':
            try:
                total_hours = Decimal(request.POST.get('total_hours', '0'))
                if total_hours < 0 or total_hours > 24:
                    raise InvalidOperation
            except InvalidOperation:
                messages.error(request, 'Enter a valid total working hours value between 0 and 24.')
                return redirect(timesheet_redirect_url)

            old_details = (
                f'check_in={timesheet_record.check_in}, check_out={timesheet_record.check_out}, '
                f'total_hours={timesheet_record.total_hours}'
            )
            timesheet_record.check_in = parse_csv_time(request.POST.get('check_in', ''))
            timesheet_record.check_out = parse_csv_time(request.POST.get('check_out', ''))
            timesheet_record.total_hours = total_hours
            timesheet_record.edited_by = request.user
            timesheet_record.action_timestamp = action_time
            timesheet_record.save(update_fields=['check_in', 'check_out', 'total_hours', 'edited_by', 'action_timestamp', 'updated_at'])
            new_details = (
                f'check_in={timesheet_record.check_in}, check_out={timesheet_record.check_out}, '
                f'total_hours={timesheet_record.total_hours}'
            )
            TimesheetAuditLog.objects.create(
                timesheet=timesheet_record,
                action='edited',
                action_by=request.user,
                details=f'Before: {old_details}; After: {new_details}',
            )
            messages.success(request, 'Timesheet updated successfully.')
            return redirect(timesheet_redirect_url)

    if selected_menu == 'timesheet' and can_access_selected_menu:
        timesheet_records = TimesheetRecord.objects.select_related('user').order_by('-date')
        if timesheet_can_manage:
            timesheet_employees = User.objects.filter(role='employee').order_by('employee_name', 'username')
            timesheet_records = timesheet_records.filter(user__in=timesheet_employees)
        elif role == 'coordinator':
            timesheet_records = timesheet_records.filter(user=request.user)
        elif is_admin_user:
            timesheet_employees = User.objects.exclude(role='admin').order_by('employee_name', 'username')
        elif not is_admin_user:
            timesheet_records = timesheet_records.filter(user=request.user)

        if timesheet_employee.isdigit() and timesheet_show_employee_fields:
            timesheet_records = timesheet_records.filter(user_id=int(timesheet_employee))

        if timesheet_date:
            parsed_date = parse_csv_date(timesheet_date)
            if parsed_date:
                timesheet_records = timesheet_records.filter(date=parsed_date)

        if timesheet_status in ['pending', 'approved', 'rejected']:
            timesheet_records = timesheet_records.filter(status=timesheet_status)

        if selected_week or timesheet_week.isdigit():
            week_number = int(timesheet_week) if timesheet_week.isdigit() else selected_week.number
            timesheet_records = [
                record for record in timesheet_records
                if record.date.isocalendar().week == week_number
            ]

        if timesheet_query:
            query = timesheet_query.lower()
            timesheet_records = [
                record for record in timesheet_records
                if query in record.status.lower()
                or query in str(record.date)
                or query in (record.employee_email or '').lower()
                or query in (record.empcode or '').lower()
                or query in (record.user.employee_name or '').lower()
                or query in (record.user.username or '').lower()
            ]

        timesheet_page = Paginator(timesheet_records, 10).get_page(request.GET.get('ts_page'))

    total_leaves = Decimal('12')
    availed_leaves = Decimal('0')
    available_leaves = total_leaves
    leave_requests = LeaveRequest.objects.none()
    manager_leave_requests = LeaveRequest.objects.none()
    hr_leave_requests = LeaveRequest.objects.none()
    leave_audit_logs = LeaveAuditLog.objects.none()
    manager_employees = []
    selected_manager_employee = None
    manager_employee_timesheet_records = []
    manager_employee_leave_requests = []
    manager_timesheet_editing_id = None

    if selected_menu == 'manager' and can_access_selected_menu:
        manager_employees = sorted(
            User.objects.filter(role__in=['employee', 'coordinator']),
            key=user_empcode_sort_key,
        )
        try:
            selected_manager_employee_id = int(request.GET.get('manager_employee', ''))
        except ValueError:
            selected_manager_employee_id = None
        selected_manager_employee = next(
            (employee for employee in manager_employees if employee.id == selected_manager_employee_id),
            None,
        )
        try:
            manager_timesheet_editing_id = int(request.GET.get('manager_ts_edit', ''))
        except ValueError:
            manager_timesheet_editing_id = None

    if request.method == 'POST' and request.POST.get('submit_leave_request') and selected_menu == 'leaves':
        leave_date = parse_csv_date(request.POST.get('leave_date_from', ''))
        leave_to_date = parse_csv_date(request.POST.get('leave_date_to', ''))
        leave_type = request.POST.get('leave_type', '').strip()
        leave_reason = request.POST.get('leave_reason', '').strip()
        leave_duration = Decimal('0')
        if leave_date and leave_to_date:
            leave_duration = count_working_days(leave_date, leave_to_date)

        leave_request = LeaveRequest(
            user=request.user,
            leave_date=leave_date,
            leave_to_date=leave_to_date,
            leave_type=leave_type,
            leave_reason=leave_reason,
            leave_duration=leave_duration,
        )
        try:
            leave_request.full_clean()
            leave_request.save()
        except ValidationError as error:
            messages.error(request, '; '.join(error.messages))
        else:
            LeaveAuditLog.objects.create(
                leave_request=leave_request,
                action='requested',
                previous_status='',
                new_status=leave_request.status,
                action_by=request.user,
                remarks=leave_reason,
            )
            messages.success(request, 'Leave request submitted successfully.')
            leave_redirect_url = f'{request.path}?menu=leaves'
            if selected_week:
                leave_redirect_url = f'{leave_redirect_url}&week={selected_week.number}'
            return redirect(leave_redirect_url)

    if request.method == 'POST' and request.POST.get('bulk_approve_manager_timesheets') and selected_menu == 'manager':
        if role != 'manager':
            messages.error(request, 'Only managers can approve timesheets.')
            return redirect(f'{request.path}?menu=manager')

        bulk_employee = next(
            (employee for employee in manager_employees if str(employee.id) == request.POST.get('employee_id')),
            None,
        )
        manager_redirect_url = f'{request.path}?menu=manager'
        if selected_week:
            manager_redirect_url = f'{manager_redirect_url}&week={selected_week.number}'
        if bulk_employee:
            manager_redirect_url = f'{manager_redirect_url}&manager_employee={bulk_employee.id}'

        if not bulk_employee:
            messages.error(request, 'Employee not found.')
            return redirect(manager_redirect_url)

        pending_records = TimesheetRecord.objects.filter(
            user=bulk_employee,
            status='pending',
        )
        if selected_week:
            pending_records = [
                record for record in pending_records
                if timesheet_record_in_week(record, selected_week)
            ]

        action_time = timezone.now()
        updated_count = 0
        for timesheet_record in pending_records:
            timesheet_record.status = 'approved'
            timesheet_record.approved_by = request.user
            timesheet_record.rejected_by = None
            timesheet_record.action_timestamp = action_time
            timesheet_record.save(update_fields=['status', 'approved_by', 'rejected_by', 'action_timestamp', 'updated_at'])
            TimesheetAuditLog.objects.create(
                timesheet=timesheet_record,
                action='approved',
                action_by=request.user,
                details='Bulk approved from manager dashboard.',
            )
            updated_count += 1

        if updated_count:
            messages.success(request, f'{updated_count} pending timesheet date(s) approved successfully.')
        else:
            messages.info(request, 'No pending timesheet dates found for approval.')
        return redirect(manager_redirect_url)

    if request.method == 'POST' and request.POST.get('manager_timesheet_action') and selected_menu == 'manager':
        if role != 'manager':
            messages.error(request, 'Only managers can update timesheets.')
            return redirect(f'{request.path}?menu=manager')

        timesheet_record = TimesheetRecord.objects.filter(
            id=request.POST.get('timesheet_id'),
            user__role__in=['employee', 'coordinator'],
        ).select_related('user').first()
        manager_redirect_url = f'{request.path}?menu=manager'
        if selected_week:
            manager_redirect_url = f'{manager_redirect_url}&week={selected_week.number}'
        if timesheet_record:
            manager_redirect_url = f'{manager_redirect_url}&manager_employee={timesheet_record.user_id}'

        if not timesheet_record:
            messages.error(request, 'Timesheet record not found.')
            return redirect(manager_redirect_url)

        action = request.POST.get('manager_timesheet_action')
        action_time = timezone.now()
        if action in ['approved', 'rejected']:
            timesheet_record.status = action
            timesheet_record.action_timestamp = action_time
            if action == 'approved':
                timesheet_record.approved_by = request.user
                timesheet_record.rejected_by = None
            else:
                timesheet_record.rejected_by = request.user
                timesheet_record.approved_by = None
            timesheet_record.save(update_fields=['status', 'approved_by', 'rejected_by', 'action_timestamp', 'updated_at'])
            TimesheetAuditLog.objects.create(
                timesheet=timesheet_record,
                action=action,
                action_by=request.user,
                details=f'Status changed to {action} from manager dashboard.',
            )
            messages.success(request, f'Timesheet {action} successfully.')
            return redirect(manager_redirect_url)

        if action == 'update':
            try:
                total_hours = Decimal(request.POST.get('total_hours', '0'))
                if total_hours < 0 or total_hours > 24:
                    raise InvalidOperation
            except InvalidOperation:
                messages.error(request, 'Enter a valid total working hours value between 0 and 24.')
                return redirect(manager_redirect_url)

            old_details = (
                f'check_in={timesheet_record.check_in}, check_out={timesheet_record.check_out}, '
                f'total_hours={timesheet_record.total_hours}'
            )
            timesheet_record.check_in = parse_csv_time(request.POST.get('check_in', ''))
            timesheet_record.check_out = parse_csv_time(request.POST.get('check_out', ''))
            timesheet_record.total_hours = total_hours
            timesheet_record.edited_by = request.user
            timesheet_record.action_timestamp = action_time
            timesheet_record.save(update_fields=['check_in', 'check_out', 'total_hours', 'edited_by', 'action_timestamp', 'updated_at'])
            new_details = (
                f'check_in={timesheet_record.check_in}, check_out={timesheet_record.check_out}, '
                f'total_hours={timesheet_record.total_hours}'
            )
            TimesheetAuditLog.objects.create(
                timesheet=timesheet_record,
                action='edited',
                action_by=request.user,
                details=f'Before: {old_details}; After: {new_details}',
            )
            messages.success(request, 'Timesheet updated successfully.')
            return redirect(manager_redirect_url)

        if action == 'delete':
            timesheet_record.delete()
            messages.success(request, 'Timesheet deleted successfully.')
            return redirect(manager_redirect_url)

    if request.method == 'POST' and request.POST.get('manager_leave_action') and selected_menu == 'manager':
        if role != 'manager':
            messages.error(request, 'Only managers can approve or reject leave requests.')
            return redirect(f'{request.path}?menu=manager')

        manager_remarks = request.POST.get('manager_remarks', '').strip()
        leave_request = LeaveRequest.objects.filter(
            id=request.POST.get('leave_request_id'),
            status='pending_manager_approval',
        ).first()
        if not leave_request:
            messages.error(request, 'Leave request not found or already processed.')
        elif leave_request.user_id == request.user.id:
            messages.error(request, 'You cannot approve or reject your own leave request.')
        elif request.POST.get('manager_leave_action') == 'approve':
            previous_status = leave_request.status
            leave_request.status = 'pending_hr_approval'
            leave_request.manager_approved_by = request.user
            leave_request.manager_remarks = manager_remarks
            leave_request.manager_action_at = timezone.now()
            leave_request.save(update_fields=['status', 'manager_approved_by', 'manager_remarks', 'manager_action_at', 'updated_at'])
            LeaveAuditLog.objects.create(
                leave_request=leave_request,
                action='manager_approved',
                previous_status=previous_status,
                new_status=leave_request.status,
                action_by=request.user,
                remarks=manager_remarks,
            )
            messages.success(request, 'Leave request approved and sent to HR.')
        elif request.POST.get('manager_leave_action') == 'reject':
            previous_status = leave_request.status
            leave_request.status = 'manager_rejected'
            leave_request.manager_approved_by = request.user
            leave_request.manager_remarks = manager_remarks
            leave_request.manager_action_at = timezone.now()
            leave_request.save(update_fields=['status', 'manager_approved_by', 'manager_remarks', 'manager_action_at', 'updated_at'])
            LeaveAuditLog.objects.create(
                leave_request=leave_request,
                action='manager_rejected',
                previous_status=previous_status,
                new_status=leave_request.status,
                action_by=request.user,
                remarks=manager_remarks,
            )
            messages.success(request, 'Leave request rejected.')
        manager_redirect_url = f'{request.path}?menu=manager'
        if selected_week:
            manager_redirect_url = f'{manager_redirect_url}&week={selected_week.number}'
        if leave_request:
            manager_redirect_url = f'{manager_redirect_url}&manager_employee={leave_request.user_id}'
        return redirect(manager_redirect_url)

    if request.method == 'POST' and request.POST.get('hr_leave_action') and selected_menu == 'hr':
        if role != 'hr':
            messages.error(request, 'Only HR can approve or reject leave requests.')
            return redirect(f'{request.path}?menu=hr')

        hr_remarks = request.POST.get('hr_remarks', '').strip()
        leave_request = LeaveRequest.objects.filter(
            id=request.POST.get('leave_request_id'),
            status='pending_hr_approval',
        ).first()
        if not leave_request:
            messages.error(request, 'Leave request not found or already processed.')
        elif leave_request.user_id == request.user.id:
            messages.error(request, 'You cannot approve or reject your own leave request.')
        elif request.POST.get('hr_leave_action') == 'approve':
            previous_status = leave_request.status
            leave_request.status = 'fully_approved'
            leave_request.hr_approved_by = request.user
            leave_request.hr_remarks = hr_remarks
            leave_request.hr_action_at = timezone.now()
            leave_request.save(update_fields=['status', 'hr_approved_by', 'hr_remarks', 'hr_action_at', 'updated_at'])
            LeaveAuditLog.objects.create(
                leave_request=leave_request,
                action='hr_approved',
                previous_status=previous_status,
                new_status=leave_request.status,
                action_by=request.user,
                remarks=hr_remarks,
            )
            messages.success(request, 'Leave request fully approved.')
        elif request.POST.get('hr_leave_action') == 'reject':
            previous_status = leave_request.status
            leave_request.status = 'rejected'
            leave_request.hr_approved_by = request.user
            leave_request.hr_remarks = hr_remarks
            leave_request.hr_action_at = timezone.now()
            leave_request.save(update_fields=['status', 'hr_approved_by', 'hr_remarks', 'hr_action_at', 'updated_at'])
            LeaveAuditLog.objects.create(
                leave_request=leave_request,
                action='hr_rejected',
                previous_status=previous_status,
                new_status=leave_request.status,
                action_by=request.user,
                remarks=hr_remarks,
            )
            messages.success(request, 'Leave request rejected.')
        hr_redirect_url = f'{request.path}?menu=hr'
        if selected_week:
            hr_redirect_url = f'{hr_redirect_url}&week={selected_week.number}'
        return redirect(hr_redirect_url)

    leave_requests = LeaveRequest.objects.filter(user=request.user).select_related(
        'manager_approved_by',
        'hr_approved_by',
    ).prefetch_related('audit_logs')
    availed_leaves = leave_requests.filter(status='fully_approved').aggregate(
        total=Sum('leave_duration')
    )['total'] or Decimal('0')
    available_leaves = total_leaves - availed_leaves
    if selected_menu == 'leaves' and selected_week:
        leave_requests = [
            leave_request for leave_request in leave_requests
            if leave_request_in_week(leave_request, selected_week)
        ]

    if selected_menu == 'manager' and can_access_selected_menu:
        for employee in manager_employees:
            employee_timesheets = TimesheetRecord.objects.filter(user=employee)
            employee_leaves = LeaveRequest.objects.filter(
                user=employee,
                status='pending_manager_approval',
            )
            if selected_week:
                employee_timesheets = [
                    record for record in employee_timesheets
                    if timesheet_record_in_week(record, selected_week)
                ]
                employee_leaves = [
                    leave_request for leave_request in employee_leaves
                    if leave_request_in_week(leave_request, selected_week)
                ]
            employee.pending_timesheet_count = sum(
                1 for record in employee_timesheets
                if record.status == 'pending'
            )
            employee.pending_leave_count = len(employee_leaves)

        if selected_manager_employee:
            manager_employee_timesheet_records = TimesheetRecord.objects.filter(
                user=selected_manager_employee,
            ).select_related('user').order_by('-date')
            manager_employee_leave_requests = LeaveRequest.objects.filter(
                user=selected_manager_employee,
                status='pending_manager_approval',
            ).select_related('user').order_by('leave_date', 'leave_to_date', 'created_at')
            if selected_week:
                manager_employee_timesheet_records = [
                    record for record in manager_employee_timesheet_records
                    if timesheet_record_in_week(record, selected_week)
                ]
                manager_employee_leave_requests = [
                    leave_request for leave_request in manager_employee_leave_requests
                    if leave_request_in_week(leave_request, selected_week)
                ]

        manager_leave_requests = manager_employee_leave_requests
        leave_audit_logs = LeaveAuditLog.objects.select_related(
            'leave_request__user',
            'action_by',
        )[:25]

    if selected_menu == 'hr' and can_access_selected_menu:
        hr_leave_requests = LeaveRequest.objects.filter(
            status='pending_hr_approval',
        ).select_related('user', 'manager_approved_by').order_by('leave_date', 'leave_to_date', 'created_at')
        if selected_week:
            hr_leave_requests = [
                leave_request for leave_request in hr_leave_requests
                if leave_request_in_week(leave_request, selected_week)
            ]
        leave_audit_logs = LeaveAuditLog.objects.select_related(
            'leave_request__user',
            'action_by',
        )[:25]

    if selected_menu == 'admin' and can_access_selected_menu:
        leave_audit_logs = LeaveAuditLog.objects.select_related(
            'leave_request__user',
            'action_by',
        )[:25]

    projection_entries = WeeklyProjectionEntry.objects.none()
    projection_day_columns = []
    projection_matrix_rows = []
    approved_leave_weekdays_for_projection = set()
    approved_leave_day_names_for_projection = []
    projection_review_summary = {
        'label': 'No Tasks',
        'badge_class': 'text-bg-secondary',
    }
    daily_hours = {}
    weekly_hours_total = 0
    adjusted_weekly_hour_limit = Decimal('45')
    approved_leave_days_for_week = Decimal('0')
    selected_week_submission = None
    if selected_week:
        adjusted_weekly_hour_limit = get_adjusted_weekly_hour_limit(request.user, selected_week)
        approved_leave_days_for_week = get_approved_leave_days_for_week(request.user, selected_week)
        approved_leave_weekdays_for_projection = get_approved_leave_weekdays_for_week(request.user, selected_week)
        approved_leave_day_names_for_projection = [
            WEEKDAY_NAMES[weekday]
            for weekday in sorted(approved_leave_weekdays_for_projection)
            if weekday in WEEKDAY_NAMES
        ]
        projection_entries = WeeklyProjectionEntry.objects.filter(
            user=request.user,
            week=selected_week,
        ).select_related('domain', 'task', 'subtask')
        projection_entries = list(projection_entries)
        for entry in projection_entries:
            if any(projection_day_matches_weekday(entry.day, weekday) for weekday in approved_leave_weekdays_for_projection):
                continue
            daily_hours[entry.day] = float(daily_hours.get(entry.day, 0)) + float(entry.hours)
            weekly_hours_total += float(entry.hours)
        projection_day_columns, projection_matrix_rows = build_projection_matrix(
            projection_entries,
            hidden_weekdays=approved_leave_weekdays_for_projection,
        )
        projection_review_summary = summarize_projection_review([
            entry for entry in projection_entries
            if not any(projection_day_matches_weekday(entry.day, weekday) for weekday in approved_leave_weekdays_for_projection)
        ])
        selected_week_submission = WeeklyProjectionSubmission.objects.filter(
            user=request.user,
            week=selected_week,
        ).first()

    assigned_employees = User.objects.none()
    coordinator_submissions = WeeklyProjectionSubmission.objects.none()
    selected_employee = None
    selected_employee_entries = WeeklyProjectionEntry.objects.none()
    coordinator_projection_day_columns = []
    coordinator_projection_matrix_rows = []
    other_team_member_entries = WeeklyProjectionEntry.objects.none()
    selected_employee_timesheet_records = TimesheetRecord.objects.none()
    coordinator_editing_entry = None
    coordinator_entry_form = WeeklyProjectionEntryForm()
    coordinator_action_entry_ids = []
    if selected_menu == 'coordinator' and can_access_selected_menu:
        assigned_employees = sorted(
            User.objects.filter(role='employee'),
            key=user_empcode_sort_key,
        )

        coordinator_submissions = WeeklyProjectionSubmission.objects.filter(
            status='pending',
            user_id__in=[employee.id for employee in assigned_employees],
        ).select_related('user', 'week').prefetch_related('user__weekly_projection_entries')

        try:
            selected_employee_id = int(request.GET.get('employee', ''))
        except ValueError:
            selected_employee_id = None

        selected_employee = next(
            (employee for employee in assigned_employees if employee.id == selected_employee_id),
            None,
        )

        if (
            request.method == 'POST'
            and request.POST.get('bulk_approve_projection_tasks')
            and selected_week
        ):
            bulk_employee_id = request.POST.get('employee_id')
            bulk_employee = next(
                (employee for employee in assigned_employees if str(employee.id) == str(bulk_employee_id)),
                None,
            )
            if not bulk_employee:
                messages.error(request, 'Employee not found.')
                return redirect(f'{request.path}?menu=coordinator&week={selected_week.number}')

            updated_count = WeeklyProjectionEntry.objects.filter(
                user=bulk_employee,
                week=selected_week,
            ).exclude(review_status='approved').update(review_status='approved')

            if updated_count:
                messages.success(request, f'{updated_count} task entries approved successfully.')
            else:
                messages.info(request, 'No pending task entries found for approval.')
            return redirect(f'{request.path}?menu=coordinator&employee={bulk_employee.id}&week={selected_week.number}')

        try:
            coordinator_editing_entry_id = int(request.GET.get('coord_edit', ''))
        except ValueError:
            coordinator_editing_entry_id = None

        if selected_employee and coordinator_editing_entry_id:
            coordinator_editing_entry = WeeklyProjectionEntry.objects.filter(
                id=coordinator_editing_entry_id,
                user=selected_employee,
                week=selected_week,
            ).first()
            if coordinator_editing_entry and coordinator_editing_entry.review_status == 'approved':
                messages.error(request, 'Approved tasks are view only.')
                return redirect(
                    f'{request.path}?menu=coordinator&employee={selected_employee.id}&week={selected_week.number}'
                )
            if coordinator_editing_entry and CoordinatorTaskAssignment.objects.filter(
                domain=coordinator_editing_entry.domain,
                task=coordinator_editing_entry.task,
                coordinator=request.user,
            ).exists():
                coordinator_entry_form = WeeklyProjectionEntryForm(instance=coordinator_editing_entry)
            else:
                coordinator_editing_entry = None

        if (
            request.method == 'POST'
            and request.POST.get('update_coordinator_task')
            and selected_employee
            and selected_week
        ):
            coordinator_editing_entry = WeeklyProjectionEntry.objects.filter(
                id=request.POST.get('entry_id'),
                user=selected_employee,
                week=selected_week,
            ).first()
            if coordinator_editing_entry and CoordinatorTaskAssignment.objects.filter(
                domain=coordinator_editing_entry.domain,
                task=coordinator_editing_entry.task,
                coordinator=request.user,
            ).exists():
                if coordinator_editing_entry.review_status == 'approved':
                    messages.error(request, 'Approved tasks are view only.')
                    return redirect(
                        f'{request.path}?menu=coordinator&employee={selected_employee.id}&week={selected_week.number}'
                    )
                coordinator_entry_form = WeeklyProjectionEntryForm(request.POST, instance=coordinator_editing_entry)
                if coordinator_entry_form.is_valid():
                    coordinator_entry = coordinator_entry_form.save(commit=False)
                    coordinator_entry.user = selected_employee
                    coordinator_entry.week = selected_week
                    if projection_day_is_approved_leave(selected_employee, selected_week, coordinator_entry.day):
                        messages.error(request, 'This employee has approved leave on that day, so projection cannot be planned.')
                        return redirect(
                            f'{request.path}?menu=coordinator&employee={selected_employee.id}&week={selected_week.number}'
                        )
                    try:
                        coordinator_entry.full_clean()
                        coordinator_entry.save()
                    except ValidationError as error:
                        coordinator_entry_form.add_error(None, error)
                    else:
                        messages.success(request, 'Employee task entry updated successfully.')
                        return redirect(
                            f'{request.path}?menu=coordinator&employee={selected_employee.id}&week={selected_week.number}'
                        )
            else:
                messages.error(request, 'You are not assigned to edit this task.')
                return redirect(
                    f'{request.path}?menu=coordinator&employee={selected_employee.id}&week={selected_week.number}'
                )

        if (
            request.method == 'POST'
            and request.POST.get('coordinator_entry_action')
            and selected_week
        ):
            coordinator_entry = WeeklyProjectionEntry.objects.filter(
                id=request.POST.get('entry_id'),
                week=selected_week,
            ).first()

            if coordinator_entry:
                action = request.POST['coordinator_entry_action']
                is_assigned_to_task = CoordinatorTaskAssignment.objects.filter(
                    domain=coordinator_entry.domain,
                    task=coordinator_entry.task,
                    coordinator=request.user,
                ).exists()

                if not is_assigned_to_task:
                    messages.error(request, 'You are not assigned to update this task.')
                elif coordinator_entry.review_status == 'approved':
                    messages.error(request, 'Approved tasks are view only.')
                elif action == 'delete':
                    coordinator_entry.delete()
                    messages.success(request, 'Employee task entry deleted successfully.')
                elif action in ['approved', 'rejected']:
                    percentage = request.POST.get('coordinator_percentage', '').strip()
                    try:
                        coordinator_entry.coordinator_percentage = Decimal(percentage) if percentage else coordinator_entry.coordinator_percentage
                        coordinator_entry.review_status = action
                        coordinator_entry.full_clean()
                        coordinator_entry.save(update_fields=['coordinator_percentage', 'review_status'])
                    except (InvalidOperation, ValidationError):
                        messages.error(request, 'Enter a valid percentage between 0 and 100.')
                    else:
                        messages.success(request, f'Task entry {action} successfully.')

            redirect_url = f'{request.path}?menu=coordinator&week={selected_week.number}'
            if selected_employee:
                redirect_url = f'{request.path}?menu=coordinator&employee={selected_employee.id}&week={selected_week.number}'
            return redirect(redirect_url)

        if selected_employee:
            selected_employee_timesheet_records = TimesheetRecord.objects.filter(
                user=selected_employee,
            ).select_related('user').order_by('-date')
            if selected_week:
                selected_employee_timesheet_records = [
                    record for record in selected_employee_timesheet_records
                    if record.date.isocalendar().week == selected_week.number
                ]

            selected_employee_entries = WeeklyProjectionEntry.objects.filter(
                user=selected_employee,
                week=selected_week,
            ).select_related('week', 'domain', 'task', 'subtask').order_by('-week__number', 'day', 'created_at')
            selected_employee_entries = list(selected_employee_entries)
            assignment_tuples = set(
                CoordinatorTaskAssignment.objects.filter(coordinator=request.user).values_list(
                    'domain_id',
                    'task_id',
                )
            )
            coordinator_action_entry_ids = [
                entry.id for entry in selected_employee_entries
                if (entry.domain_id, entry.task_id) in assignment_tuples
            ]
            coordinator_hidden_weekdays = get_approved_leave_weekdays_for_week(selected_employee, selected_week)
            coordinator_projection_day_columns, coordinator_projection_matrix_rows = build_projection_matrix(
                selected_employee_entries,
                hidden_weekdays=coordinator_hidden_weekdays,
            )

        assigned_task_filters = CoordinatorTaskAssignment.objects.filter(coordinator=request.user).values_list(
            'domain_id',
            'task_id',
        )
        assigned_task_pairs = list(assigned_task_filters)
        if assigned_task_pairs and selected_week:
            other_team_member_entries = WeeklyProjectionEntry.objects.filter(
                week=selected_week,
            ).select_related('user', 'week', 'domain', 'task', 'subtask')

            if selected_employee:
                other_team_member_entries = other_team_member_entries.exclude(user=selected_employee)

            other_team_member_entries = [
                entry for entry in other_team_member_entries
                if (entry.domain_id, entry.task_id) in assigned_task_pairs
            ]

    coordinators = User.objects.none()
    admin_assignments = CoordinatorTaskAssignment.objects.none()
    admin_domains = ProjectionDomain.objects.none()
    admin_tasks = ProjectionTask.objects.none()
    editing_assignment = None
    if selected_menu == 'admin' and can_access_selected_menu:
        coordinators = User.objects.filter(role='coordinator').order_by('employee_name', 'username')
        admin_domains = ProjectionDomain.objects.all().order_by('name')
        admin_assignments = CoordinatorTaskAssignment.objects.select_related(
            'domain',
            'task',
            'subtask',
            'coordinator',
        )

        try:
            editing_assignment_id = int(request.GET.get('mapping', ''))
        except ValueError:
            editing_assignment_id = None

        if editing_assignment_id:
            editing_assignment = admin_assignments.filter(id=editing_assignment_id).first()
            if editing_assignment:
                admin_tasks = ProjectionTask.objects.filter(domain=editing_assignment.domain).order_by('name')

        if request.method == 'POST' and request.POST.get('save_coordinator_mapping'):
            assignment = None
            mapping_id = request.POST.get('mapping_id')
            if mapping_id:
                assignment = admin_assignments.filter(id=mapping_id).first()

            assignment = assignment or CoordinatorTaskAssignment()
            assignment.domain_id = request.POST.get('admin_domain')
            assignment.task_id = request.POST.get('admin_task')
            assignment.subtask = None
            assignment.coordinator_id = request.POST.get('admin_coordinator')

            try:
                assignment.full_clean()
                assignment.save()
            except ValidationError as error:
                messages.error(request, '; '.join(error.messages))
            else:
                messages.success(request, 'Coordinator task mapping saved successfully.')
                return redirect(f'{request.path}?menu=admin')

        if request.method == 'POST' and request.POST.get('delete_biometric_import'):
            import_batch = BiometricCSVImport.objects.filter(
                id=request.POST.get('import_batch_id')
            ).first()
            if import_batch:
                TimesheetRecord.objects.filter(import_batch=import_batch).delete()
                if import_batch.csv_file:
                    import_batch.csv_file.delete(save=False)
                import_batch.delete()
                messages.success(request, 'Biometric file deleted successfully.')
            else:
                messages.error(request, 'Biometric file not found.')
            return redirect(f'{request.path}?menu=admin')

        if request.method == 'POST' and request.POST.get('upload_biometric_csv'):
            csv_file = request.FILES.get('biometric_csv')
            if not csv_file:
                messages.error(request, 'Select a biometric CSV file to upload.')
            elif not csv_file.name.lower().endswith(('.csv', '.xls', '.xlsx')):
                messages.error(request, 'Only CSV, XLS, and XLSX files are supported.')
            else:
                import_batch = import_biometric_csv(csv_file, request.user)
                messages.success(request, f'Biometric CSV imported successfully. Records processed: {import_batch.imported_count}.')
                return redirect(f'{request.path}?menu=admin')

    biometric_imports = BiometricCSVImport.objects.none()
    if is_admin_user:
        biometric_imports = BiometricCSVImport.objects.select_related('uploaded_by')[:5]

    return render(
        request,
        'accounts/dashboard.html',
        {
            'dashboard_tabs': dashboard_tabs,
            'selected_menu': selected_menu,
            'can_access_selected_menu': can_access_selected_menu,
            'work_weeks': work_weeks,
            'projection_work_weeks': projection_work_weeks,
            'selected_week': selected_week,
            'current_week_number': current_week_number,
            'max_projection_week_number': max_projection_week_number,
            'projection_week_is_editable': projection_week_is_editable,
            'projection_form': projection_form,
            'projection_entries': projection_entries,
            'projection_day_columns': projection_day_columns,
            'projection_matrix_rows': projection_matrix_rows,
            'projection_review_summary': projection_review_summary,
            'approved_leave_day_names_for_projection': approved_leave_day_names_for_projection,
            'daily_hours_json': daily_hours,
            'weekly_hours_total': weekly_hours_total,
            'adjusted_weekly_hour_limit': adjusted_weekly_hour_limit,
            'approved_leave_days_for_week': approved_leave_days_for_week,
            'timesheet_page': timesheet_page,
            'timesheet_query': timesheet_query,
            'timesheet_date': timesheet_date,
            'timesheet_week': timesheet_week,
            'timesheet_status': timesheet_status,
            'timesheet_employee': timesheet_employee,
            'timesheet_employees': timesheet_employees,
            'timesheet_editing_id': timesheet_editing_id,
            'timesheet_can_manage': timesheet_can_manage,
            'timesheet_show_employee_fields': timesheet_show_employee_fields,
            'timesheet_column_count': timesheet_column_count,
            'total_leaves': total_leaves,
            'available_leaves': available_leaves,
            'availed_leaves': availed_leaves,
            'leave_requests': leave_requests,
            'manager_leave_requests': manager_leave_requests,
            'manager_employees': manager_employees,
            'selected_manager_employee': selected_manager_employee,
            'manager_employee_timesheet_records': manager_employee_timesheet_records,
            'manager_employee_leave_requests': manager_employee_leave_requests,
            'manager_timesheet_editing_id': manager_timesheet_editing_id,
            'hr_leave_requests': hr_leave_requests,
            'leave_audit_logs': leave_audit_logs,
            'editing_entry': editing_entry,
            'editing_entry_day': editing_entry.day if editing_entry else '',
            'editing_entry_hours': float(editing_entry.hours) if editing_entry else 0,
            'selected_week_submission': selected_week_submission,
            'assigned_employees': assigned_employees,
            'coordinator_submissions': coordinator_submissions,
            'selected_employee': selected_employee,
            'selected_employee_entries': selected_employee_entries,
            'coordinator_projection_day_columns': coordinator_projection_day_columns,
            'coordinator_projection_matrix_rows': coordinator_projection_matrix_rows,
            'selected_employee_timesheet_records': selected_employee_timesheet_records,
            'other_team_member_entries': other_team_member_entries,
            'coordinator_editing_entry': coordinator_editing_entry,
            'coordinator_entry_form': coordinator_entry_form,
            'coordinator_action_entry_ids': coordinator_action_entry_ids,
            'coordinators': coordinators,
            'admin_domains': admin_domains,
            'admin_tasks': admin_tasks,
            'admin_assignments': admin_assignments,
            'editing_assignment': editing_assignment,
            'biometric_imports': biometric_imports,
            'is_admin_user': is_admin_user,
            'role': role,
        },
    )


@login_required
def custom_logout(request):
    logout(request)
    return redirect('home')


@login_required
def tasks_by_domain(request):
    domain_id = request.GET.get('domain_id', '')
    if not domain_id.isdigit():
        return JsonResponse({'tasks': []})

    tasks = ProjectionTask.objects.filter(
        domain_id=domain_id
    ).order_by('name')
    return JsonResponse({
        'tasks': [{'id': task.id, 'name': task.name} for task in tasks]
    })


@login_required
def subtasks_by_task(request):
    task_id = request.GET.get('task_id', '')
    if not task_id.isdigit():
        return JsonResponse({'subtasks': []})

    subtasks = ProjectionSubtask.objects.filter(
        task_id=task_id
    ).order_by('name')
    return JsonResponse({
        'subtasks': [{'id': subtask.id, 'name': subtask.name} for subtask in subtasks]
    })
