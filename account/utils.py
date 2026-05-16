import imaplib
import os
import pandas as pd

ROLE_MAP = {
    'coordinator': 'coordinator',
    'tl': 'coordinator',
    'team lead': 'coordinator',
    'employee': 'employee',
    'staff': 'employee',
    'manager': 'manager',
    'hr': 'hr',
    'human resources': 'hr',
    'admin': 'admin',
    'administrator': 'admin',
}


def normalize_role(role):
    if not role:
        return None
    role_text = str(role).strip().lower()
    if role_text == 'nan':
        return None
    return ROLE_MAP.get(role_text)


def authenticate_hostinger(email, password):
    mail = imaplib.IMAP4_SSL('imap.hostinger.com', 993)
    try:
        mail.login(email, password)
        return True
    except imaplib.IMAP4.error:
        return False
    finally:
        try:
            mail.logout()
        except Exception:
            pass


def load_role_sheet(path):
    if not os.path.exists(path):
        return None

    try:
        df = pd.read_excel(path, engine='openpyxl')    
    except PermissionError:
        print('Permission denied reading role sheet:', path)
        return None
    except Exception as e:
        print('Error loading role sheet:', e)
        return None

    if 'Email' not in df.columns or 'Role' not in df.columns:
        return None

    df['Email'] = df['Email'].astype(str).str.strip().str.lower()
    df['Role'] = df['Role'].astype(str).str.strip().str.lower()
    return df


def get_role_for_email(email, df):
    if df is None or 'Email' not in df.columns or 'Role' not in df.columns:
        return None

    match = df.loc[df['Email'] == email, 'Role']
    if match.empty:
        return None
    return normalize_role(match.iloc[0])


def clean_sheet_value(value):
    value = str(value).strip()
    if value.lower() == 'nan':
        return ''
    return value


def sync_users_from_role_sheet(df, user_model):
    if df is None:
        return

    for _, row in df.iterrows():
        email = str(row.get('Email', '')).strip().lower()
        if not email or email == 'nan':
            continue

        role = normalize_role(row.get('Role'))
        empcode = clean_sheet_value(row.get('empcode', ''))
        employee_name = clean_sheet_value(row.get('employee_name', ''))
        coordinator_email = clean_sheet_value(row.get('coordinator_email', '')).lower()
        coordinator_name = clean_sheet_value(row.get('coordinator_name', ''))

        user, _ = user_model.objects.get_or_create(
            username=email,
            defaults={
                'email': email,
                'role': role or 'employee',
                'empcode': empcode,
                'employee_name': employee_name,
                'coordinator_email': coordinator_email,
                'coordinator_name': coordinator_name,
            }
        )

        user.email = email
        user.role = role or 'employee'
        user.empcode = empcode
        user.employee_name = employee_name
        user.coordinator_email = coordinator_email
        user.coordinator_name = coordinator_name
        user.save()
