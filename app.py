import re
import time
from datetime import datetime
import streamlit as st
import pandas as pd
import gspread
from google.oauth2.service_account import Credentials

# ---------------------------------------------
# GOOGLE SHEETS UTILITIES
# ---------------------------------------------
STUDENTS_WS = "students"
FEEDBACK_WS = "feedback"

# Canonical headers and alias maps for each worksheet
STUDENTS_HEADERS = [
    "id",
    "student_name",
    "student_id",
    "age",
    "email",
    "program",
    "status",
    "comments",
    "created_at",
]

STUDENTS_ALIASES = {
    "name": "student_name",
    "full_name": "student_name",
    "student name": "student_name",
    "sid": "student_id",
    "student-id": "student_id",
    "enrollment_status": "status",
    "enrollment status": "status",
    "created": "created_at",
    "created at": "created_at",
    "date_created": "created_at",
    "date": "created_at",
}

FEEDBACK_HEADERS = [
    "id",
    "student_id",
    "q1_easy",
    "q2_time",
    "q3_confusing",
    "q4_errors_helpful",
    "q5_recommendations",
    "q6_ui_clarity",
    "q7_navigation",
    "q8_label_clarity",
    "q9_device",
    "q10_missing",
    "q11_overall",
    "q12_reuse",
    "q13_bugs",
    "submitted_at",
]

FEEDBACK_ALIASES = {
    "student id": "student_id",
    "submitted": "submitted_at",
    "submitted at": "submitted_at",
    "recommendations": "q5_recommendations",
    "ui clarity": "q6_ui_clarity",
    "label clarity": "q8_label_clarity",
    "device": "q9_device",
    "overall": "q11_overall",
    "reuse": "q12_reuse",
    "bugs": "q13_bugs",
}


def _get_gspread_client() -> gspread.Client:
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive.readonly",
    ]
    sa_info = st.secrets["gcp_service_account"]
    creds = Credentials.from_service_account_info(sa_info, scopes=scopes)
    return gspread.authorize(creds)


def _open_spreadsheet():
    sheet_url = st.secrets.get("SHEET_URL")
    if not sheet_url:
        raise RuntimeError(
            "SHEET_URL missing in Streamlit secrets. Add SHEET_URL pointing to your Google Sheet."
        )
    client = _get_gspread_client()
    return client.open_by_url(sheet_url)


@st.cache_resource(ttl=300)
def _get_cached_client():
    """Cache the gspread client for 5 minutes"""
    return _get_gspread_client()


@st.cache_resource(ttl=600)
def _get_spreadsheet_cached():
    """Cache the Spreadsheet handle to avoid repeated metadata fetches."""
    sheet_url = st.secrets.get("SHEET_URL")
    if not sheet_url:
        raise RuntimeError("SHEET_URL missing in Streamlit secrets.")
    client = _get_cached_client()
    return client.open_by_url(sheet_url)


def _with_retry(func, *args, max_tries: int = 5, base_delay: float = 0.5, **kwargs):
    """
    Execute a gspread call with exponential backoff on 429/5xx errors to mitigate quota spikes.
    """
    tries = 0
    while True:
        try:
            return func(*args, **kwargs)
        except gspread.exceptions.APIError as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status in (429, 500, 502, 503, 504) and tries < max_tries - 1:
                delay = base_delay * (2 ** tries)
                time.sleep(delay)
                tries += 1
                continue
            raise


def _normalize_header_key(name: str) -> str:
    """Normalize header names for comparisons: lower, trim, underscores for spaces/dashes."""
    if name is None:
        return ""
    name = str(name).strip().lower()
    # Replace sequences of whitespace and dashes with underscores
    name = re.sub(r"[\s\-]+", "_", name)
    return name


def _ensure_headers(ws, desired_headers: list[str], alias_map: dict[str, str] | None = None) -> None:
    """
    Ensure the worksheet first row contains the canonical desired headers.
    - Renames known alias headers to their canonical names (header row update only)
    - Appends any missing desired headers at the end (non-destructive)
    - Keeps unknown/extra columns intact to avoid data loss
    """
    alias_map = alias_map or {}
    # Build normalized alias mapping (normalized_key -> canonical)
    normalized_alias: dict[str, str] = {}
    for k, v in alias_map.items():
        normalized_alias[_normalize_header_key(k)] = v
    # Also map canonical names to themselves for convenience
    for h in desired_headers:
        normalized_alias.setdefault(_normalize_header_key(h), h)

    try:
        current_headers = _with_retry(ws.row_values, 1)
    except Exception:
        current_headers = []

    # If no headers, set them fresh
    if not current_headers:
        _with_retry(ws.resize, cols=len(desired_headers))
        _with_retry(ws.update, "1:1", [desired_headers])
        return

    # Map/rename existing headers where safe
    seen = set()  # track names we already used to avoid duplicates
    new_headers: list[str] = []
    for hdr in current_headers:
        norm = _normalize_header_key(hdr)
        candidate = normalized_alias.get(norm, hdr or "")
        # Avoid introducing duplicate canonical names: if already used, keep original
        if candidate in seen:
            new_headers.append(hdr)
        else:
            new_headers.append(candidate)
            seen.add(candidate)

    # Append any missing desired headers
    for h in desired_headers:
        if h not in new_headers:
            new_headers.append(h)

    # Apply only if changed
    if new_headers != current_headers:
        _with_retry(ws.resize, cols=len(new_headers))
        _with_retry(ws.update, "1:1", [new_headers])


def _ensure_worksheets_and_headers():
    sh = _get_spreadsheet_cached()

    # --- Students worksheet ---
    try:
        ws_students = _with_retry(sh.worksheet, STUDENTS_WS)
    except gspread.WorksheetNotFound:
        ws_students = _with_retry(sh.add_worksheet, title=STUDENTS_WS, rows=1000, cols=len(STUDENTS_HEADERS))
        _with_retry(ws_students.append_row, STUDENTS_HEADERS)
    else:
        _ensure_headers(ws_students, STUDENTS_HEADERS, STUDENTS_ALIASES)

    # --- Feedback worksheet ---
    try:
        ws_feedback = _with_retry(sh.worksheet, FEEDBACK_WS)
    except gspread.WorksheetNotFound:
        ws_feedback = _with_retry(sh.add_worksheet, title=FEEDBACK_WS, rows=1000, cols=len(FEEDBACK_HEADERS))
        _with_retry(ws_feedback.append_row, FEEDBACK_HEADERS)
    else:
        _ensure_headers(ws_feedback, FEEDBACK_HEADERS, FEEDBACK_ALIASES)

    return sh


# ---------------------------------------------
# HEADER-ALIGNED APPEND HELPERS
# ---------------------------------------------
def _append_row_by_header(ws, row_dict: dict, desired_headers: list[str], alias_map: dict[str, str] | None = None,
                          value_input_option: str = "USER_ENTERED") -> None:
    """
    Append a row to the worksheet aligning values to the CURRENT header row order.
    Guarantees each value lands under the correct header, even if columns were reordered
    or extra columns exist in the sheet.

    Steps:
    - Ensure headers first (normalize aliases, add missing canonical headers) without destroying data.
    - Read header row 1 to get the actual column order in the sheet.
    - Build a list of cell values matching that order using keys from `row_dict` (canonical keys).
    - Unknown/extra headers get blank values.
    - Append using `USER_ENTERED` to respect numeric/date formatting.
    """
    # Ensure the worksheet has the full canonical headers present
    _ensure_headers(ws, desired_headers, alias_map or {})

    # Fetch the current header row order (post-ensure)
    headers = ws.row_values(1)

    # Align provided values to header order
    aligned = [row_dict.get(h, "") for h in headers]

    # Append the aligned row
    ws.append_row(aligned, value_input_option=value_input_option)


# ---------------------------------------------
# VALIDATION
# ---------------------------------------------
SID_PATTERN = re.compile(r"^STU-\d{5}$")
EMAIL_PATTERN = re.compile(r"^[\w\.-]+@[\w\.-]+\.\w+$")


def _normalize_name(name: str) -> str:
    name = (name or "").strip()
    name = " ".join(name.split())
    return name.lower()


def validate_registration(data: dict) -> list[str]:
    errors = []
    name = data.get("student_name", "").strip()
    sid = data.get("student_id", "").strip()
    age = data.get("age")
    email = data.get("email", "").strip()
    program = data.get("program", "").strip()
    status = data.get("status", "").strip()
    comments = data.get("comments", "").strip()

    if not name:
        errors.append("Student name is required")
    elif len(name) < 2:
        errors.append("Student name must be at least 2 characters")

    if not sid:
        errors.append("Student ID is required")
    elif not SID_PATTERN.fullmatch(sid):
        errors.append("Student ID must match STU-12345 format")

    if age in (None, ""):
        errors.append("Age is required")
    else:
        try:
            age_val = int(age)
            if age_val < 16 or age_val > 100:
                errors.append("Age must be between 16 and 100")
        except ValueError:
            errors.append("Age must be a number")

    if not email:
        errors.append("Email is required")
    elif not EMAIL_PATTERN.match(email):
        errors.append("Please enter a valid email address")

    if not program:
        errors.append("Program is required")

    if not status:
        errors.append("Enrollment status is required")

    if comments and len(comments) < 10:
        errors.append("Comments must be at least 10 characters if provided")

    return errors


# ---------------------------------------------
# DATA ACCESS
# ---------------------------------------------
def _next_id(records: list[dict]) -> int:
    if not records:
        return 1
    try:
        return max(int(r.get("id", 0) or 0) for r in records) + 1
    except Exception:
        return len(records) + 1


def insert_student(data: dict) -> tuple[bool, str]:
    try:
        sh = _ensure_worksheets_and_headers()
        ws = _with_retry(sh.worksheet, STUDENTS_WS)
        records = _with_retry(ws.get_all_records)
        sid = data["student_id"].strip()
        if any((r.get("student_id") or "").strip() == sid for r in records):
            return False, "This Student ID already exists"

        new_name_norm = _normalize_name(data.get("student_name", ""))
        if new_name_norm and any(
                _normalize_name(r.get("student_name", "")) == new_name_norm for r in records
        ):
            return False, "This student name already exists"

        # Build dict keyed by canonical headers to guarantee correct column mapping
        row_dict = {
            "id": _next_id(records),
            "student_name": data["student_name"].strip(),
            "student_id": sid,
            "age": int(data["age"]),
            "email": data["email"].strip(),
            "program": data["program"].strip(),
            "status": data["status"].strip(),
            "comments": data.get("comments", "").strip(),
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        _append_row_by_header(ws, row_dict, STUDENTS_HEADERS, STUDENTS_ALIASES)
        # Invalidate short-lived data caches so UI reflects the new record immediately
        try:
            st.cache_data.clear()
        except Exception:
            pass
        return True, "Student registered successfully"
    except Exception as e:
        return False, f"Error saving student: {e}"


@st.cache_data(ttl=20)
def list_students() -> pd.DataFrame:
    """Fetch the current student list with short caching to reduce API reads."""
    sh = _get_spreadsheet_cached()
    ws = _with_retry(sh.worksheet, STUDENTS_WS)
    records = _with_retry(ws.get_all_records)
    if not records:
        return pd.DataFrame(columns=["id", "student_name", "student_id", "program", "status", "created_at"])
    df = pd.DataFrame.from_records(records)
    for col in ["id", "student_name", "student_id", "program", "status", "created_at"]:
        if col not in df.columns:
            df[col] = None
    df = df[["id", "student_name", "student_id", "program", "status", "created_at"]]
    if not df.empty and "created_at" in df.columns:
        try:
            df["created_at"] = pd.to_datetime(df["created_at"])
            df = df.sort_values("created_at", ascending=False)
        except Exception:
            pass
    return df


def insert_feedback(data: dict) -> tuple[bool, str]:
    try:
        sh = _ensure_worksheets_and_headers()
        ws = _with_retry(sh.worksheet, FEEDBACK_WS)
        records = _with_retry(ws.get_all_records)
        row_dict = {
            "id": _next_id(records),
            "student_id": data["student_id"].strip(),
            "q1_easy": data.get("q1_easy"),
            "q2_time": data.get("q2_time"),
            "q3_confusing": data.get("q3_confusing"),
            "q4_errors_helpful": data.get("q4_errors_helpful"),
            "q5_recommendations": data.get("q5_recommendations"),
            "q6_ui_clarity": data.get("q6_ui_clarity"),
            "q7_navigation": data.get("q7_navigation"),
            "q8_label_clarity": data.get("q8_label_clarity"),
            "q9_device": data.get("q9_device"),
            "q10_missing": data.get("q10_missing"),
            "q11_overall": data.get("q11_overall"),
            "q12_reuse": data.get("q12_reuse"),
            "q13_bugs": data.get("q13_bugs"),
            "submitted_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        _append_row_by_header(ws, row_dict, FEEDBACK_HEADERS, FEEDBACK_ALIASES)
        # Invalidate short-lived data caches so UI reflects the new record immediately
        try:
            st.cache_data.clear()
        except Exception:
            pass
        return True, "Feedback submitted"
    except Exception as e:
        return False, f"Error saving feedback: {e}"


@st.cache_data(ttl=20)
def list_feedback(student_id: str | None = None) -> pd.DataFrame:
    """Fetch the feedback list with short caching to reduce API reads."""
    sh = _get_spreadsheet_cached()
    ws = _with_retry(sh.worksheet, FEEDBACK_WS)
    records = _with_retry(ws.get_all_records)
    if not records:
        return pd.DataFrame(columns=[
            "id", "student_id", "q1_easy", "q2_time", "q3_confusing", "q4_errors_helpful",
            "q5_recommendations", "q6_ui_clarity", "q7_navigation", "q8_label_clarity",
            "q9_device", "q10_missing", "q11_overall", "q12_reuse", "q13_bugs", "submitted_at",
        ])
    df = pd.DataFrame.from_records(records)
    if student_id:
        df = df[df["student_id"].astype(str) == str(student_id)]
    if "submitted_at" in df.columns:
        try:
            df["submitted_at"] = pd.to_datetime(df["submitted_at"])
            df = df.sort_values("submitted_at", ascending=False)
        except Exception:
            pass
    return df


# ---------------------------------------------
# UI SECTIONS
# ---------------------------------------------
def page_register():
    # Hero section
    st.markdown("""
        <div style='text-align: center; padding: 2rem 0 1rem 0;'>
            <h1 style='color: #1f77b4; font-size: 2.5rem; margin-bottom: 0.5rem;'>🎓 Student Registration</h1>
            <p style='color: #666; font-size: 1.1rem;'>Join our academic community</p>
        </div>
    """, unsafe_allow_html=True)

    # Show success message from feedback
    fb_msg = st.session_state.pop("feedback_success", None)
    if fb_msg:
        st.success(f"✅ {fb_msg}")

    # Show info if user tried to access Feedback without registering
    reg_required = st.session_state.pop("registration_required", None)
    if reg_required:
        st.info(f"ℹ️ {reg_required}")

    # Registration form in a nice container
    with st.container():
        st.markdown("### 📝 Registration Information")

        with st.form("registration_form", clear_on_submit=False):
            # Personal Information Section
            st.markdown("#### Personal Details")
            col1, col2 = st.columns(2)

            with col1:
                student_name = st.text_input(
                    "Full Name *",
                    placeholder="e.g., John Smith",
                    help="Enter your full name as it appears on official documents"
                )
                age = st.number_input(
                    "Age *",
                    min_value=16,
                    max_value=100,
                    step=1,
                    help="Must be between 16 and 100"
                )

            with col2:
                student_id = st.text_input(
                    "Student ID *",
                    placeholder="STU-12345",
                    help="Format: STU-##### (e.g., STU-12345)"
                )
                email = st.text_input(
                    "Email Address *",
                    placeholder="student@example.com",
                    help="Use your official or personal email"
                )

            # Academic Information Section
            st.markdown("#### Academic Information")
            col3, col4 = st.columns(2)

            with col3:
                program = st.selectbox(
                    "Program of Study *",
                    [
                        "",
                        "Computer Science",
                        "Information Technology",
                        "Data Science",
                        "Cybersecurity",
                        "Business Administration",
                    ],
                    help="Select your current program"
                )

            with col4:
                status = st.selectbox(
                    "Enrollment Status *",
                    ["", "Full-time", "Part-time", "Alumni"],
                    help="Your current enrollment status"
                )

            # Additional Comments
            st.markdown("#### Additional Information (Optional)")
            comments = st.text_area(
                "Comments or Special Notes",
                placeholder="Share any additional information (minimum 10 characters if provided)",
                help="Optional: Add any comments, special requirements, or notes",
                height=100
            )

            st.markdown("<br>", unsafe_allow_html=True)

            # Submit button with styling
            col_btn1, col_btn2, col_btn3 = st.columns([1, 2, 1])
            with col_btn2:
                submitted = st.form_submit_button(
                    "🚀 Submit Registration",
                    use_container_width=True,
                    type="primary"
                )

            if submitted:
                with st.spinner("Submitting registration..."):
                    data = {
                        "student_name": student_name,
                        "student_id": student_id,
                        "age": age,
                        "email": email,
                        "program": program,
                        "status": status,
                        "comments": comments,
                    }
                    errors = validate_registration(data)
                    if errors:
                        st.error("⚠️ Please fix the following errors:")
                        for e in errors:
                            st.error(f"• {e}")
                    else:
                        ok, msg = insert_student(data)
                        if ok:
                            st.session_state["prefill_sid"] = student_id
                            st.session_state["registration_success"] = msg or "Registration submitted successfully."
                            st.session_state["page"] = "Feedback"
                            st.rerun()
                        else:
                            st.error(f"❌ {msg}")

    # Recent registrations section intentionally removed to avoid showing PII on the main page
    # per request: do not show recent registrations on the Register page.


def page_feedback():
    # Hero section
    st.markdown("""
        <div style='text-align: center; padding: 2rem 0 1rem 0;'>
            <h1 style='color: #2ca02c; font-size: 2.5rem; margin-bottom: 0.5rem;'>💬 Student Feedback</h1>
            <p style='color: #666; font-size: 1.1rem;'>Help us improve the registration experience</p>
        </div>
    """, unsafe_allow_html=True)

    # Show success message from registration
    reg_msg = st.session_state.pop("registration_success", None)
    if reg_msg:
        st.success(f"✅ {reg_msg}")
        st.info("👇 Please complete the feedback form below to help us improve!")

    prefill_sid = st.session_state.get("prefill_sid")

    # Enforce access: Feedback must be reached via Registration
    if not prefill_sid:
        st.session_state["registration_required"] = (
            "Please complete the registration form before providing feedback."
        )
        st.session_state["page"] = "Register"
        st.rerun()
        return

    # Locked Student ID (no dropdown/manual entry)
    with st.container():
        st.text_input(
            "Student ID",
            value=prefill_sid,
            disabled=True,
            help="Locked from registration"
        )
        student_id = prefill_sid

    # Feedback form
    with st.form("feedback_form", clear_on_submit=True):
        st.markdown("### 📋 Basic Questions")

        col1, col2 = st.columns(2)
        with col1:
            q1_easy = st.selectbox(
                "1️⃣ Was the form easy to understand?",
                ["", "Yes", "Somewhat", "No"]
            )
            q2_time = st.text_input(
                "2️⃣ How long did it take to complete?",
                placeholder="e.g., 5 minutes"
            )

        with col2:
            q4_errors_helpful = st.selectbox(
                "4️⃣ Were the error messages helpful?",
                ["", "Very helpful", "Somewhat", "Not helpful"]
            )
            q9_device = st.selectbox(
                "9️⃣ What device did you use?",
                ["", "Desktop", "Laptop", "Tablet", "Phone"]
            )

        q3_confusing = st.text_area(
            "3️⃣ What parts were confusing?",
            placeholder="Describe any confusing sections...",
            height=80
        )

        q5_recommendations = st.text_area(
            "5️⃣ Any recommendations?",
            placeholder="Share your suggestions for improvement...",
            height=80
        )

        st.markdown("---")
        st.markdown("### ⭐ User Experience Ratings")

        col3, col4, col5 = st.columns(3)
        with col3:
            q6_ui_clarity = st.slider(
                "6️⃣ UI Clarity",
                min_value=1,
                max_value=5,
                value=3,
                help="How clear was the interface?"
            )
        with col4:
            q8_label_clarity = st.slider(
                "8️⃣ Label Clarity",
                min_value=1,
                max_value=5,
                value=3,
                help="Were field labels clear?"
            )
        with col5:
            q11_overall = st.slider(
                "🎯 Overall Satisfaction",
                min_value=1,
                max_value=5,
                value=3,
                help="Overall experience rating"
            )

        col6, col7 = st.columns(2)
        with col6:
            q7_navigation = st.selectbox(
                "7️⃣ Was navigation straightforward?",
                ["", "Yes", "Somewhat", "No"]
            )
        with col7:
            q12_reuse = st.selectbox(
                "🔄 Would you use this form again?",
                ["", "Yes", "No"]
            )

        q10_missing = st.text_area(
            "🔍 Was anything missing or hard to find?",
            placeholder="Let us know if we missed something...",
            height=80
        )

        q13_bugs = st.text_area(
            "🐛 Did you encounter any bugs?",
            placeholder="Describe any technical issues...",
            height=80
        )

        st.markdown("<br>", unsafe_allow_html=True)

        # Submit button
        col_btn1, col_btn2, col_btn3 = st.columns([1, 2, 1])
        with col_btn2:
            submitted = st.form_submit_button(
                "📤 Submit Feedback",
                use_container_width=True,
                type="primary"
            )

        if submitted:
            with st.spinner("Submitting feedback..."):
                sid_err = None
                if not student_id or not SID_PATTERN.fullmatch(student_id):
                    sid_err = "Please provide a valid Student ID in STU-12345 format"

                if sid_err:
                    st.error(f"❌ {sid_err}")
                else:
                    ok, msg = insert_feedback({
                        "student_id": student_id,
                        "q1_easy": q1_easy or None,
                        "q2_time": q2_time or None,
                        "q3_confusing": q3_confusing or None,
                        "q4_errors_helpful": q4_errors_helpful or None,
                        "q5_recommendations": q5_recommendations or None,
                        "q6_ui_clarity": int(q6_ui_clarity) if q6_ui_clarity is not None else None,
                        "q7_navigation": q7_navigation or None,
                        "q8_label_clarity": int(q8_label_clarity) if q8_label_clarity is not None else None,
                        "q9_device": q9_device or None,
                        "q10_missing": q10_missing or None,
                        "q11_overall": int(q11_overall) if q11_overall is not None else None,
                        "q12_reuse": q12_reuse or None,
                        "q13_bugs": q13_bugs or None,
                    })
                    if ok:
                        st.session_state["feedback_success"] = msg or "Feedback submitted successfully."
                        st.session_state.pop("prefill_sid", None)
                        st.session_state["page"] = "Register"
                        st.rerun()
                    else:
                        st.error(f"❌ {msg}")


def page_view_feedback():
    # Hero section
    st.markdown("""
        <div style='text-align: center; padding: 2rem 0 1rem 0;'>
            <h1 style='color: #d62728; font-size: 2.5rem; margin-bottom: 0.5rem;'>📈 Feedback Dashboard</h1>
            <p style='color: #666; font-size: 1.1rem;'>View and analyze student feedback</p>
        </div>
    """, unsafe_allow_html=True)

    # Controls
    right_col = st.columns([1, 5, 1])[2]
    with right_col:
        if st.button("🔄 Refresh Data", use_container_width=True):
            # Clear short-lived data caches to force fresh reads from Sheets
            try:
                st.cache_data.clear()
            except Exception:
                pass
            st.rerun()

    # Get all feedback data (no dropdown / no filtering by Student ID)
    with st.spinner("Loading feedback data..."):
        df = list_feedback()

    if df.empty:
        st.info("📭 No feedback submissions yet. Check back soon!")
    else:
        # Summary metrics
        st.markdown("### 📊 Quick Stats")
        metric_col1, metric_col2, metric_col3, metric_col4 = st.columns(4)

        with metric_col1:
            st.metric("Total Responses", len(df))
        with metric_col2:
            if "q11_overall" in df.columns:
                try:
                    # Convert to numeric, treating empty strings and non-numeric as NaN
                    numeric_ratings = pd.to_numeric(df["q11_overall"], errors='coerce')
                    avg_rating = numeric_ratings.mean()
                    st.metric("Avg Rating", f"{avg_rating:.1f}/5" if not pd.isna(avg_rating) else "N/A")
                except Exception:
                    st.metric("Avg Rating", "N/A")
            else:
                st.metric("Avg Rating", "N/A")
        with metric_col3:
            unique_students = df["student_id"].nunique()
            st.metric("Unique Students", unique_students)
        with metric_col4:
            if "q12_reuse" in df.columns:
                reuse_yes = (df["q12_reuse"] == "Yes").sum()
                reuse_pct = (reuse_yes / len(df) * 100) if len(df) > 0 else 0
                st.metric("Would Reuse", f"{reuse_pct:.0f}%")
            else:
                st.metric("Would Reuse", "N/A")

        st.markdown("---")
        st.markdown("### 📝 Detailed Feedback")

        # Display feedback table without any PII (no Student IDs)
        df_disp = df.rename(columns={
            "q1_easy": "Easy?",
            "q2_time": "Time",
            "q3_confusing": "Confusing Parts",
            "q4_errors_helpful": "Errors Helpful?",
            "q5_recommendations": "Recommendations",
            "q6_ui_clarity": "UI Clarity",
            "q7_navigation": "Navigation",
            "q8_label_clarity": "Label Clarity",
            "q9_device": "Device",
            "q10_missing": "Missing Features",
            "q11_overall": "Overall",
            "q12_reuse": "Would Reuse?",
            "q13_bugs": "Bugs Reported",
            "submitted_at": "Submitted",
        })

        # Drop Student ID column if present to ensure no PII is shown
        df_disp = df_disp.drop(columns=["student_id", "Student ID"], errors="ignore")

        st.dataframe(
            df_disp,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Submitted": st.column_config.DatetimeColumn(width="medium"),
            }
        )

        st.caption(f"📌 Showing {len(df)} feedback submission(s)")


# ---------------------------------------------
# APP ENTRY
# ---------------------------------------------
def main():
    st.set_page_config(
        page_title="Student Registration & Feedback",
        page_icon="🎓",
        layout="wide",
        initial_sidebar_state="collapsed"
    )

    # Custom CSS for better styling
    st.markdown("""
        <style>
        .stButton>button {
            font-weight: 600;
            border-radius: 8px;
            padding: 0.5rem 2rem;
        }
        .stTextInput>div>div>input, .stSelectbox>div>div>select {
            border-radius: 6px;
        }
        .stTextArea>div>div>textarea {
            border-radius: 6px;
        }
        div[data-testid="stMetricValue"] {
            font-size: 1.8rem;
        }
        </style>
    """, unsafe_allow_html=True)

    # Initialize sheets
    try:
        _ensure_worksheets_and_headers()
    except Exception as e:
        st.error(f"⚠️ Failed to initialize Google Sheets. Please check your configuration.\n\nDetails: {e}")
        return

    # Navigation
    if "page" not in st.session_state:
        st.session_state["page"] = "Register"

    # Top navigation tabs
    col1, col2, col3 = st.columns([1, 1, 1])
    with col1:
        if st.button("🎓 Registration", use_container_width=True,
                     type="primary" if st.session_state["page"] == "Register" else "secondary"):
            st.session_state["page"] = "Register"
            st.rerun()
    with col2:
        # Grey-out (disable) Feedback when registration hasn't been completed in this session
        feedback_disabled = not bool(st.session_state.get("prefill_sid"))
        if st.button(
            "💬 Feedback",
            use_container_width=True,
            type="primary" if st.session_state["page"] == "Feedback" else "secondary",
            disabled=feedback_disabled,
            help=("Complete Registration first to provide feedback" if feedback_disabled else None),
        ):
            st.session_state["page"] = "Feedback"
            st.rerun()
    with col3:
        if st.button("📈 Dashboard", use_container_width=True,
                     type="primary" if st.session_state["page"] == "View Feedback" else "secondary"):
            st.session_state["page"] = "View Feedback"
            st.rerun()

    st.markdown("<br>", unsafe_allow_html=True)

    # Page routing
    page = st.session_state["page"]
    if page == "Register":
        page_register()
    elif page == "Feedback":
        page_feedback()
    else:
        page_view_feedback()


if __name__ == "__main__":
    main()