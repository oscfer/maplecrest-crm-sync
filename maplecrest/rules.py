"""Every rule the sync applies, why it is the way it is, and who decided it. The review app shows these on each
proposal, so a reviewer sees the reasoning, not only the outcome. One source: the classifier takes the
duplicate ladder from here, and the app takes the texts.

decided_by: "task"   a business rule (the standard operating procedure)
            "owner"  an operator decision
            "design" a design choice
"""

DECIDED_BY = {"task": "Business rule", "owner": "Operator decision", "design": "Design choice"}

# The ladder that picks which of several accounts at one address survives. Each step decides only when every
# earlier step ties. (label, why this step sits here)
SURVIVOR_STEPS = [
    ("Under Maplecrest", "Keeping the account that already sits under Maplecrest changes the least in the CRM."),
    ("Has revenue or receivables", "Billing history must stay on an account that stays active."),
    ("Under a brand Maplecrest acquired", "The acquired brand's account is the community's existing record from before the acquisition."),
    ("Phone matches the website", "A sign that this is the record someone keeps up to date."),
    ("Address text matches the website exactly", "Another sign of the record someone keeps up to date."),
    ("Lowest account id", "A fixed tie-break, so every run picks the same account."),
]
SURVIVOR_ORDER_WHY = ("Ordered from what changes the CRM least, to what protects billing, to signs of the record people "
                      "maintain; the last step only breaks ties.")

RULES = {
    "match_address": dict(
        title="Matching: the address decides",
        rule="A CRM account matches a website community when the street number, street, state, and zip or city agree. "
             "A similar name counts only when the state and the zip or street number also agree; a name alone never counts.",
        why="Names are reused across operators and states (a Calloway Manor exists in Colorado); an address identifies the building.",
        decided_by="design"),
    "create_new": dict(
        title="No CRM account yet: create one",
        rule="Create an account under Maplecrest with the website's name, address, phone and care type, status Active, and a note. "
             "Revenue and receivables are never sent.",
        why="The community exists and the CRM has no record of it; any billing history belongs to other accounts.",
        decided_by="task"),
    "duplicates": dict(
        title="Several accounts at one address",
        rule="One survives, chosen by the ladder below. The others get duplicate_of_account = the survivor and status Inactive, with a note.",
        why="The CRM has no merge or delete, so the copies stay and point at the survivor.",
        decided_by="task"),
    "survivor_order": dict(
        title="Which duplicate survives",
        rule="The ladder below, step by step.",
        why=SURVIVOR_ORDER_WHY,
        decided_by="design"),
    "duplicate_money": dict(
        title="A duplicate with revenue and receivables is never made Inactive",
        rule="Under another owner it only gets chow_current_account; under the same parent it is left for a person.",
        why="Billing needs an account with money on it kept as it is.",
        decided_by="design"),
    "chow_rule": dict(
        title="Wrong parent: change of ownership or re-parent",
        rule="If the account has lifetime revenue above zero and outstanding receivables above zero, it is left exactly as it is: "
             "a new account is created under Maplecrest and the old one points to it (chow_current_account). Otherwise it is re-parented.",
        why="The standard operating procedure: billing needs the old account preserved when it has money on it.",
        decided_by="task"),
    "website_wins": dict(
        title="Name and address: the website's value is written",
        rule="When the name, street, city, state or zip truly differs, the website's value is written. Abbreviations "
             "(St / Street, NW / Northwest) never count as a difference.",
        why="The operator's own website is the most current source for its own communities; abbreviation-only changes would be churn.",
        decided_by="design"),
    "phone": dict(
        title="Phone: the website's number",
        rule="Written on the surviving account when the digits differ; formatting never counts. Duplicates and old change of "
             "ownership accounts keep theirs.",
        why="The website is current, and accounts being retired stay untouched.",
        decided_by="owner"),
    "care_type": dict(
        title="Care type: only when the CRM's value is not offered",
        rule="Written only when the CRM's care type is none of the website's offerings (mapped to the CRM's values).",
        why="A community with several offerings has several right answers; replacing one right answer with another is churn.",
        decided_by="design"),
    "orphan_successor": dict(
        title="No longer on the website, another owner at the same address",
        rule="With revenue and receivables on the old account: only chow_current_account is set, to the new owner's account. "
             "Without: the old account becomes a duplicate of it and Inactive.",
        why="The community was evidently sold, and the new owner already has its account; another one would be a duplicate.",
        decided_by="design"),
    "orphan_needs_review": dict(
        title="No longer on the website, no successor found",
        rule="Status Needs Review and a note; a person settles it with Resolve.",
        why="Nothing says whether it closed or was sold; Inactive would claim more than is known. Needs Review is a status the CRM allows.",
        decided_by="design"),
    "orphan_decide": dict(
        title="No longer on the website, with revenue and receivables",
        rule="Nothing is written; the item waits for a person's decision (Resolve).",
        why="The account must stay exactly as it is, not even flagged.",
        decided_by="design"),
    "retired_contacts": dict(
        title="Contacts on accounts Maplecrest no longer runs",
        rule="An active contact on an account that changed owner (to Maplecrest or away from it), or that left the website "
             "and is set to Needs Review, is reported as a finding. Nothing is written: the old account stays as it is, the "
             "new Maplecrest account gets only the website's administrator, and a person moves or deactivates the contact "
             "by hand if needed.",
        why="The account is kept untouched for billing, and nothing says where the person works now, so only a person can tell.",
        decided_by="owner"),
    "alternative": dict(
        title="A person's alternative",
        rule="The reviewer rejected the proposal and chose another fix: which account survives, which existing account "
             "is the community, or other field values. Re-parent or change of ownership is never a choice: the procedure "
             "decides it for the account that survives. The proposal's contact changes go with it. It is checked and "
             "approved like any other.",
        why="Only a person can overrule a judgement call for one case; the change of ownership procedure is a must, not a "
            "judgement call. The result still goes through the same checks before writing.",
        decided_by="owner"),
    "resolution": dict(
        title="A person's decision (Resolve)",
        rule="Closed: Inactive. Sold: the change of ownership rule decides how. Still Maplecrest: back to Active.",
        why="Only a person knows what happened; the rule still decides how the CRM records it.",
        decided_by="owner"),
}


RULES.update({
    "crm_after_website": dict(
        title="The CRM's own data comes after the website",
        rule="Once every website check has run, the CRM is checked against itself, but only on accounts the website checks "
             "did not match, flag or change.",
        why="The website is evidence from outside the CRM, so it wins; keeping the two apart means they can never pull "
            "one account in opposite directions.",
        decided_by="owner"),
    "crm_data_proposal": dict(
        title="A proposal from the CRM's own data: only what the data proves",
        rule="A change is proposed only when the CRM's own data gives the answer: a duplicate still Active becomes "
             "Inactive; a duplicate or change of ownership link that points at an account which itself points further "
             "is pointed at the end of the chain; a phone, 9-digit zip or written-out state is rewritten in the format "
             "the CRM's other records use. It writes only the field its check reads.",
        why="No guess is ever written. Once applied, each proposal makes its own check pass and cannot set off another "
            "check, so re-runs settle instead of going round in circles.",
        decided_by="design"),
    "site_statements": dict(
        title="What the website says about the operator as a whole",
        rule="Beyond each community's page, the website's own statements are checked: the number of communities on "
             "the homepage (fewer found means one may be missing), the states on the About page (a community or "
             "operator account elsewhere is suspect), and the corporate office in the footer (the parent account's "
             "address: street, city and state; the zip is not on the website, so it is left as it is).",
        why="Each is the operator's own word, like the community pages, so it ranks with the website checks.",
        decided_by="owner"),
    "administrator": dict(
        title="The website's administrator against the CRM's contacts",
        rule="Each community's page names its administrator. If no contact of that facility (its matched accounts, "
             "and accounts linked to them as duplicate or change of ownership) has that name, the person is added as "
             "a contact with the title Administrator (name only: the website gives no email or phone for them), and "
             "any other active Administrator contact of the facility is deactivated. For a new account the contact is "
             "added inside the same proposal. Where the name does match, it is added to the match evidence, and the "
             "contact is set active and titled Administrator if it is not, and any other active Administrator contact "
             "of the facility is deactivated. If the person is a contact on one other account, that contact moves here "
             "instead of a second one being added; if the name is on several accounts, or several communities name "
             "the person, it is a finding for a person to settle.",
        why="A stale administrator means outreach goes to the wrong person. Deactivating keeps the old contact's "
            "history; nothing is deleted. Reject if the old contact only changed role.",
        decided_by="owner"),
    "contacts_follow": dict(
        title="Contacts follow their account",
        rule="When an account is marked as a duplicate, its contacts move to the surviving account in the same "
             "proposal. An active contact on an Inactive account is deactivated.",
        why="Contacts left on a duplicate or closed account are lost to outreach; moving or deactivating them "
            "keeps every person reachable from one live account.",
        decided_by="design"),
    "reactivate": dict(
        title="An Inactive account at a listed address comes back",
        rule="An Inactive account (not linked as duplicate or change of ownership) whose address matches a community "
             "on the website is matched like any other, and set back to Active.",
        why="The website shows the community is open; keeping its account Inactive would hide it from sales.",
        decided_by="design"),
    "crm_needs_review": dict(
        title="Problems the data cannot settle: Needs Review",
        rule="When the CRM's own data shows a problem with no answer in the data (a broken or circular link, a "
             "parent problem, an Inactive account still owing money, two accounts at one address, an account outside "
             "the states the operator lists, a zip that does not belong to the state, a format that cannot be "
             "rewritten), the account gets status Needs Review and a note listing every reason, in one proposal.",
        why="A person has to look; the status and note make that visible in the CRM itself, not only in this app.",
        decided_by="design"),
    "shared_email": dict(
        title="One email, one person",
        rule="When contacts share an email, a person picks who keeps it on the finding's page; the others' email is "
             "cleared in a proposal.",
        why="Nothing in the data says whose address it is, so a person decides; the write itself is still reviewed.",
        decided_by="owner"),

    "finding": dict(
        title="A finding: reported, nothing written",
        rule="Inconsistent but the right fix is not in the data (a link to a missing account or a circle of links, an "
             "Inactive account still owed money, several active accounts at one address, contact problems): the item "
             "writes nothing. Fix it in the CRM by hand, then dismiss it with Reject; it does not come back.",
        why="Guessing would write wrong data with confidence. Contacts are never written because the CRM's "
            "specification does not define the contact update body.",
        decided_by="design"),
})


# Each kind of finding, in the order the Findings page lists them.
FINDING_LABELS = {
    "site_count": "Fewer communities found than the website states",
    "site_state": "Community in a state the operator does not list",
    "account_state": "Operator account in a state the operator does not list",
    "admin_differs": "Website administrator differs from the CRM's",
    "admin_missing": "Website administrator not among the CRM's contacts",
    "admin_elsewhere": "Website administrator is a contact on another account",
    "link_missing": "Link to an account that does not exist",
    "link_cycle": "Links that go round in a circle",
    "link_inactive": "Current owner's account is Inactive",
    "parent_missing": "Parent company account does not exist",
    "parent_inactive": "Parent company account is Inactive",
    "parent_nested": "Parent company under another parent",
    "inactive_with_ar": "Inactive, but money still owed",
    "same_address": "Several active accounts at one address",
    "contact_no_account": "Contact on an account that does not exist",
    "contact_on_duplicate": "Contact on a duplicate account",
    "contact_on_inactive": "Active contact on an Inactive account",
    "contact_on_retired": "Active contact on an account Maplecrest no longer runs",
    "contact_bad_email": "Contact email not valid",
    "contact_shared_email": "One email, different people",
    "contact_operator_email": "Operator email on an account outside the operator",
}
FINDING_ORDER = list(FINDING_LABELS)


def survivor_ladder(cands, marks, survivor_id):
    """For each candidate: its mark at every step and where it lost. `marks` maps account id -> the tuple of
    booleans for the steps before the id tie-break."""
    rows = []
    s_marks = marks[survivor_id]
    for a in sorted(cands, key=lambda a: a["account_id"]):
        m = list(marks[a["account_id"]])
        if a["account_id"] == survivor_id:
            result = "survives"
        else:
            step = next((i for i, (x, y) in enumerate(zip(m, s_marks)) if x != y), None)
            result = (f"loses at step {step + 1}: {SURVIVOR_STEPS[step][0].lower()}" if step is not None
                      else f"loses at step {len(SURVIVOR_STEPS)}: higher account id")
        rows.append({"account_id": a["account_id"], "name": a.get("name"), "marks": m, "result": result})
    return rows


def applied(p):
    """The rules that decided proposal p, as the deciding code recorded them (evidence["rules"]). Proposals
    stored before rules were recorded fall back to for_proposal, which infers them."""
    recorded = (p.get("evidence") or {}).get("rules")
    if recorded:
        return [k for k in recorded if k in RULES]
    return for_proposal(p["kind"], p["operations"], p["evidence"])


def for_proposal(kind, operations, evidence):
    """Fallback for proposals stored before the deciding code recorded its rules: the rules inferred from
    the proposal's kind, writes and evidence."""
    keys = []
    ev = evidence or {}
    if kind == "crm-data":
        keys = ["crm_after_website"]
        if any((o.get("set") or {}).get("status") == "Needs Review" for o in operations):
            return keys + ["crm_needs_review"]
        if any(o["op"] == "update_contact" and ({"account_id", "is_active"} & set(o.get("set") or {})) for o in operations):
            return keys + ["contacts_follow"]
        return keys + ["crm_data_proposal"]
    if kind == "contacts":
        return ["administrator"]
    if kind == "resolve-email":
        return ["shared_email", "resolution"]
    if kind == "finding":
        check = ev.get("check", "")
        if check.startswith("admin_"):
            return ["administrator"]
        if check == "contact_on_retired":
            return ["retired_contacts"]
        if ev.get("source") == "website":
            return ["site_statements"]
        return ["crm_after_website", "finding"]
    if ev.get("corporate_office"):
        return ["site_statements", "website_wins"]
    if kind.startswith("resolve-"):
        keys.append("resolution")
        if ev.get("sop"):
            keys.append("chow_rule")
        return keys
    if kind == "orphan-decide":
        return ["orphan_decide"]
    if kind in ("orphan-chow", "orphan-duplicate"):
        return ["orphan_successor"] + (["chow_rule"] if ev.get("sop") else [])
    if kind == "orphan-review":
        return ["orphan_needs_review"]
    if ev.get("matches"):
        keys.append("match_address")
    if kind == "create":
        return ["match_address", "create_new"]
    if len(ev.get("matches") or []) > 1:
        keys += ["duplicates", "survivor_order"]
        if any(o.get("sop_expect") == "chow" and o["op"] == "update" and "chow_current_account" in (o.get("set") or {})
               and o["set"]["chow_current_account"] != "$new" for o in operations):
            keys.append("duplicate_money")
    if ev.get("sop"):
        keys.append("chow_rule")
    fields = {k for o in operations if o["op"] == "update" for k in (o.get("set") or {})}
    if fields & {"name", "billing_street", "billing_city", "billing_state", "billing_zip"}:
        keys.append("website_wins")
    if "phone" in fields:
        keys.append("phone")
    if "care_type" in fields:
        keys.append("care_type")
    if any(o["op"] == "update" and (o.get("set") or {}).get("status") == "Active" for o in operations):
        keys.append("reactivate")
    if any(o["op"] == "update_contact" and "account_id" in (o.get("set") or {}) for o in operations):
        keys.append("contacts_follow")
    if any(o["op"] == "create_contact" for o in operations):
        keys.append("administrator")
    return list(dict.fromkeys(keys))
