"""Application constants, field definitions, and Katsina State geographical scope."""

from enum import Enum


class JobStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    WAITING_VERIFICATION = "WAITING_VERIFICATION"
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_ERRORS = "COMPLETED_WITH_ERRORS"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


class OutputFormat(str, Enum):
    JSON = "JSON"
    EXCEL = "EXCEL"
    WORD = "WORD"


class WordReportMode(str, Enum):
    AGGREGATE = "AGGREGATE"
    INDIVIDUAL_PROFILES = "INDIVIDUAL_PROFILES"
    BOTH = "BOTH"


DEFAULT_PORTAL_URL = "https://apcregistration.com"
DEFAULT_LOGIN_URL = "https://apcregistration.com/admin/login"

# Authorized geographical scope: Katsina State (34 Local Government Areas)
# Used for UI selection and validation; actual portal filter values are
# dynamically inspected and matched against the live portal.
TARGET_STATE = "Katsina"
KATSINA_LGAS: list[str] = [
    "BAKORI",
    "BATAGARAWA",
    "BATSARI",
    "BAURE",
    "BINDAWA",
    "CHARANCHI",
    "DAN MUSA",
    "DANDUME",
    "DANJA",
    "DAURA",
    "DUTSI",
    "DUTSIN-MA",
    "FASKARI",
    "FUNTUA",
    "INGAWA",
    "JIBIA",
    "KAFUR",
    "KAITA",
    "KANKARA",
    "KANKIA",
    "KATSINA",
    "KURFI",
    "KUSADA",
    "MAI'ADUA",
    "MALUFASHI",
    "MANI",
    "MASHI",
    "MATAZU",
    "MUSAWA",
    "RIMI",
    "SABUWA",
    "SAFANA",
    "SANDAMU",
    "ZANGO",
]

# Listing table fields (available directly from All Members table)
LISTING_FIELDS: list[str] = [
    "member_id",
    "first_name",
    "middle_name",
    "last_name",
    "phone",
    "state",
    "lga",
    "ward",
]

# Standard member detail fields (non-sensitive)
STANDARD_DETAIL_FIELDS: list[str] = [
    "member_id",
    "full_name",
    "title",
    "gender",
    "date_of_birth",
    "marital_status",
    "phone",
    "alternate_phone",
    "email",
    "address",
    "occupation",
    "religion",
    "tribe",
    "state",
    "lga",
    "ward",
    "polling_unit",
    "inec_id",
    "registration_date",
    "payment_status",
]

# Sensitive financial fields — disabled by default, require explicit authorization
SENSITIVE_DETAIL_FIELDS: list[str] = [
    "bank",
    "account_name",
    "account_number",
]

ALL_SELECTABLE_FIELDS: list[str] = STANDARD_DETAIL_FIELDS + SENSITIVE_DETAIL_FIELDS

FIELD_LABELS: dict[str, str] = {
    "member_id": "Member ID",
    "first_name": "First Name",
    "middle_name": "Middle Name",
    "last_name": "Last Name",
    "full_name": "Full Name",
    "title": "Title",
    "gender": "Gender",
    "date_of_birth": "Date of Birth",
    "marital_status": "Marital Status",
    "phone": "Phone",
    "alternate_phone": "Alternate Phone",
    "email": "Email",
    "address": "Address",
    "occupation": "Occupation",
    "religion": "Religion",
    "tribe": "Tribe",
    "state": "State",
    "lga": "LGA",
    "ward": "Ward",
    "polling_unit": "Polling Unit",
    "inec_id": "INEC ID",
    "registration_date": "Registration Date",
    "payment_status": "Payment Status",
    "bank": "Bank",
    "account_name": "Account Name",
    "account_number": "Account Number",
}

DEFAULT_SELECTED_FIELDS: list[str] = list(STANDARD_DETAIL_FIELDS)

KEYRING_SERVICE_NAME = "APC_Membership_Extraction_System"
EXCEL_MAX_ROWS_PER_SHEET = 1_000_000  # Safe margin below Excel's 1,048,576 row limit
