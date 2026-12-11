"""What an account write may contain, as far as the evidence shows.

Sources, in order: the standard operating procedure (status values), the baseline snapshot (the real CRM's own
records: fields, types, formats) and the API specification (which documents no body schema at all).
The local copy of the CRM API refuses anything outside these rules, so the simulation fails where the
real CRM might; apply also checks every body against them before sending it.
"""
import re

ACCOUNT_FIELDS = ("account_id", "name", "parent_id", "parent_name", "billing_street", "billing_city", "billing_state",
                  "billing_zip", "care_type", "status", "phone", "lifetime_revenue", "outstanding_ar",
                  "chow_current_account", "duplicate_of_account", "note", "created_by_candidate", "updated_at")
READ_ONLY = {"account_id", "parent_name", "created_by_candidate", "updated_at"}   # set by the CRM, never sent
BILLING = {"lifetime_revenue", "outstanding_ar"}                                  # billing data: we never write it
WRITABLE = set(ACCOUNT_FIELDS) - READ_ONLY - BILLING

STATUSES = ("Active", "Inactive", "Needs Review")                                 # the standard operating procedure
CARE_TYPES = ("Skilled Nursing", "Assisted Living", "Memory Care", "Independent Living", "")   # baseline values
ID_RE = re.compile(r"^001[0-9A-Z]{15}$")                                          # baseline: 18 chars, "001..."
PHONE_RE = re.compile(r"^\(\d{3}\) \d{3}-\d{4}$")                                 # baseline: all 121 phones
ZIP_RE = re.compile(r"^\d{5}$")
STATE_RE = re.compile(r"^[A-Z]{2}$")
LINKS = ("parent_id", "chow_current_account", "duplicate_of_account")


def account_errors(fields, existing_ids, account_id=None, creating=False):
    """List of (field, message) problems with a POST (creating) or PATCH body. Empty list = acceptable.
    existing_ids=None checks formats only (apply's own check, before sending; the CRM checks the links)."""
    errs = []
    if not isinstance(fields, dict):
        return [("body", "must be a JSON object")]
    for k in fields:
        if k in READ_ONLY:
            errs.append((k, "is set by the CRM and cannot be written"))
        elif k in BILLING:
            errs.append((k, "is billing data; the sync never writes it"))
        elif k not in WRITABLE:
            errs.append((k, "is not an account field"))
    for k, v in fields.items():
        if k in WRITABLE and not isinstance(v, str):
            errs.append((k, f"must be text, got {type(v).__name__}"))
    if errs:
        return errs
    if creating and not fields.get("name", "").strip():
        errs.append(("name", "is required"))
    if "name" in fields and not creating and not fields["name"].strip():
        errs.append(("name", "cannot be empty"))
    if "status" in fields and fields["status"] not in STATUSES:
        errs.append(("status", f"must be one of {', '.join(STATUSES)}"))
    if "care_type" in fields and fields["care_type"] not in CARE_TYPES:
        errs.append(("care_type", f"must be one of {', '.join(c for c in CARE_TYPES if c)} (or empty)"))
    if fields.get("phone") and not PHONE_RE.match(fields["phone"]):
        errs.append(("phone", "must look like (555) 123-4567"))
    if fields.get("billing_zip") and not ZIP_RE.match(fields["billing_zip"]):
        errs.append(("billing_zip", "must be 5 digits"))
    if fields.get("billing_state") and not STATE_RE.match(fields["billing_state"]):
        errs.append(("billing_state", "must be a 2-letter state code"))
    for k in LINKS:
        v = fields.get(k)
        if v:
            known = existing_ids is not None and v in existing_ids
            if not ID_RE.match(v) and not known:
                errs.append((k, "is not an account id"))
            elif existing_ids is not None and not known:
                errs.append((k, f"points to {v}, which does not exist"))
            elif account_id and v == account_id:
                errs.append((k, "cannot point to the account itself"))
    return errs


# ---- contacts (same evidence: the snapshot's 67 contact records; the specification documents no body) ----
CONTACT_FIELDS = ("contact_id", "account_id", "name", "title", "email", "phone", "is_active", "created_by_candidate", "updated_at")
CONTACT_READ_ONLY = {"contact_id", "created_by_candidate", "updated_at"}
CONTACT_WRITABLE = set(CONTACT_FIELDS) - CONTACT_READ_ONLY
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


def contact_errors(fields, existing_account_ids, creating=False):
    """List of (field, message) problems with a contact POST (creating) or PATCH body. Empty list = acceptable.
    existing_account_ids=None checks formats only."""
    errs = []
    if not isinstance(fields, dict):
        return [("body", "must be a JSON object")]
    for k, v in fields.items():
        if k in CONTACT_READ_ONLY:
            errs.append((k, "is set by the CRM and cannot be written"))
        elif k not in CONTACT_WRITABLE:
            errs.append((k, "is not a contact field"))
        elif k == "is_active" and not isinstance(v, bool):
            errs.append((k, "must be true or false"))
        elif k != "is_active" and not isinstance(v, str):
            errs.append((k, f"must be text, got {type(v).__name__}"))
    if errs:
        return errs
    if creating and not fields.get("name", "").strip():
        errs.append(("name", "is required"))
    if "name" in fields and not fields["name"].strip():
        errs.append(("name", "cannot be empty"))
    if creating and not fields.get("account_id"):
        errs.append(("account_id", "is required"))
    if fields.get("email") and not EMAIL_RE.match(fields["email"]):
        errs.append(("email", "is not an email address"))
    if fields.get("phone") and not PHONE_RE.match(fields["phone"]):
        errs.append(("phone", "must look like (555) 123-4567"))
    v = fields.get("account_id")
    if v:
        known = existing_account_ids is not None and v in existing_account_ids
        if not ID_RE.match(v) and not known:
            errs.append(("account_id", "is not an account id"))
        elif existing_account_ids is not None and not known:
            errs.append(("account_id", f"points to {v}, which does not exist"))
    return errs
