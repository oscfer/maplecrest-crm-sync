# Maplecrest CRM sync

Every day this tool reads the Maplecrest Senior Living website, matches each community to the accounts in the
CRM, and proposes fixes:

- wrong parent company
- change of ownership
- duplicate accounts
- new communities
- outdated names, addresses and phones
- accounts Maplecrest no longer lists

A person reviews each proposal, with its evidence, in a small app that runs on their own computer. Only approved
changes are written to the CRM, through its application programming interface (API). Nothing else ever writes.

The project is self-contained. It ships with a small mock website and a mock CRM API (`mockserver/`) filled with
placeholder data, so everything below runs on one computer with no network and no account anywhere.

> All companies, people, addresses and phone numbers in the bundled data (`mockserver/` and `tests/data/`) are
> fictional. Any resemblance to a real organisation, person, address or number is a coincidence.

## Quick start (offline)

Needs Python 3.11 or newer (<https://www.python.org>). Run these from the project folder.

1. Set up the environment. When it asks for the CRM token, just press Enter: the bundled demo CRM needs none:

   ```bash
   python install.py                      # Windows: py install.py
   ```

2. Review the proposals in the app, which opens at <http://127.0.0.1:8010>. Double-click the start file for your
   system (`run-app.sh`, `run-app.command` or `run-app.bat`), or run:

   ```bash
   .venv/bin/python -m maplecrest app
   ```

   The mock website and CRM API (`mockserver/`) starts by itself when the app or `maplecrest run` needs it, and
   stops when they stop. It serves the website at <http://127.0.0.1:8001> and the CRM API at
   <http://127.0.0.1:8001/api/v1>, and accepts any bearer token. To run it on its own:
   `.venv/bin/python -m mockserver --port 8001`.

3. Refresh the proposals from the website and the mock CRM, and store them (the app's **Refresh proposals**
   button does the same):

   ```bash
   .venv/bin/python -m maplecrest run
   ```

To start the demo over, stop the app and delete the `data/` and `snapshots/` folders.

If another program already uses port 8010, the app says so and does not open that program. Start it on another
port with `.venv/bin/python -m maplecrest app --port 8011`. A real CRM token can be put in `.env` as
`CRM_TOKEN=...` (with `SITE_URL` and `CRM_API_URL` pointing at that server); without one, the token
`demo-token` is used for a local server.

The app starts in read mode, where Approve is disabled. Switch to **simulate** mode in its header to approve
proposals against a local copy of the CRM and see the result, without touching the mock CRM (see Modes).

The commands in this file use `.venv/bin/python`. On Windows, use `.venv\Scripts\python` instead.

## Set up

Works on Windows, macOS and Linux, and needs Python 3.11 or newer.

| System  | To start the app |
|---------|------------------|
| Windows | Double-click `run-app.bat` |
| macOS   | Double-click `run-app.command` |
| Linux   | Double-click `run-app.sh`, or run it in a terminal |

The first time, the start file runs the guided setup (`install.py`). The setup:

1. creates `.venv`;
2. installs what the app needs;
3. asks for the CRM token and saves it in `.env`, which is never committed;
4. checks everything.

The setup can also be run by hand, and the check on its own:

```bash
python install.py                      # Windows: py install.py
.venv/bin/python -m maplecrest check
```

### Settings

Settings come from the environment, or from lines in `.env` in the project folder (an environment variable wins
over `.env`). Every one has a default that points at the local mock.

| Setting | Default | Effect |
|---------|---------|--------|
| `SITE_URL` | `http://127.0.0.1:8001` | Base address of the operator's website |
| `CRM_API_URL` | `SITE_URL` + `/api/v1` | Base address of the CRM API |
| `CRM_TOKEN` | none | The CRM API token, sent as a bearer token. The setup writes it to `.env`. With the mock, any non-empty value works |
| `CRM_MODE` | `read` | The mode the command line uses: `read`, `simulate` or `write` (the app switches modes in its header) |
| `MAPLECREST_WRITES_ENABLED` | on for the bundled mock, off for any other server | `1` makes write mode available, `0` turns it off, even for the mock. A CRM other than the bundled mock needs `1`. Restart the app after changing it |
| `MAPLECREST_ISOLATED` | off | Set to `1` to make no request of any kind to the website or the CRM; the app works from the starting copy, and says so in a banner |
| `MAPLECREST_PARENT_ID` | none | Only needed if Maplecrest's parent account cannot be found by name |
| `MAPLECREST_PARENT_NAME` | `Maplecrest Senior Living` | Name of the operator's parent account |
| `ACQUIRED_BRANDS` | `Larkspur Care Group;Thistledown Communities` | Brands the operator acquired, separated by `;` |
| `OPERATOR_EMAIL_DOMAIN` | `maplecrestliving.example` | The operator's email domain: a contact with it on an account outside the operator hints at a missed link |
| `STATE_DIR` | `data/` | Where the local databases are kept |
| `SNAPSHOTS_DIR` | `snapshots/` | Where saved copies of the website and CRM are kept |
| `SNAPSHOT_DIR` | newest `baseline_*` | Use this one saved copy as the starting copy |

Pointing `SITE_URL`, `CRM_API_URL` and `CRM_TOKEN` at another server is all it takes to run the tool against it.
Everything specific to the operator's website (page layout, names, care types) is in `maplecrest/site.py`.

### Starting copy and snapshots

Every refresh first saves what it pulls from the website and CRM in `snapshots/capture_<time>/`, keeping the
newest 5, so each proposal can be traced back to its inputs.

No copy of any CRM ships with the project. The first refresh is also kept for good as the *starting copy*
(`snapshots/baseline_<date>/`): the CRM as it was before the app wrote anything. The **Check the CRM** page
compares the CRM against it. To start over from the CRM as it is now (this only reads):

```bash
.venv/bin/python -m maplecrest snapshot     # saves a new starting copy, snapshots/baseline_<today>/
```

`snapshots/` stays on this computer and is never committed.

Nothing depends on a particular CRM. Maplecrest's parent account and the brands it acquired are found by name on
every run, and the whole CRM is read, whatever its size.

## Use it

### 1. Refresh the proposals

Three ways to refresh: the daily schedule, the **Refresh proposals** button in the app, or this command:

```bash
.venv/bin/python -m maplecrest run            # add --dry-run to print the proposals without storing them
```

A refresh only reads the website and the CRM, and stores proposals in the app's own database
(`data/state.db`). It never writes to the CRM.

A sanity gate stops the run, proposing nothing, if the website or the CRM returns less than 90% of the last good
read. That way, an outage can't make every account look like it left Maplecrest.

### 2. Review them in the app

Start the app as in Set up, or with:

```bash
.venv/bin/python -m maplecrest app            # --port N for another port, --no-browser to not open one
```

It opens at <http://127.0.0.1:8010> and answers only on this computer.

Each proposal shows:

- the website record and the matched CRM accounts, and why they matched;
- the change of ownership check: lifetime revenue and outstanding accounts receivable;
- every write, in order, with the current value and the new one;
- **How this was decided**: each rule applied, why, and where the rule comes from. For duplicates, a table shows
  every candidate at each step of the survivor order, and the step where it lost.

Each proposal also says where it comes from:

- the website;
- the CRM's own data, checked after the website;
- a person's decision, made in **Resolve**.

Besides each community's page, the website's own statements are checked: how many communities it serves, the
states it lists, the corporate office, and each community's administrator.

The actions on a proposal:

| Action | What it does |
|--------|--------------|
| **Approve** | Writes the proposal |
| **Reject** | Records the decision and its reason; a decided proposal is never proposed again |
| **Reject with an alternative** | Rejects the proposal and saves another fix as a new proposal, checked and approved like any other. The fix can be which duplicate survives, an existing account instead of a new one, or other values for any field or contact. Re-parent or change of ownership is never a choice: the rule decides it for whichever account survives. The proposal's contact changes go with the alternative, and the reason is recorded on both |
| **Previous / Next proposal** | At the top of each proposal and under its buttons. Moves through the list in the order you last opened it (its sort, grouping and filter), skipping proposals decided since |

**Proposals and findings are different things:**

- **Proposal:** a change to the CRM, written only if you approve it.
  - A problem the data shows but can't settle, such as an Inactive account still owed money, becomes a
    proposal to set the account to Needs Review, with the reasons in its note.
  - Proposals also add, move and deactivate contacts. Contacts are never deleted.
- **Finding:** a problem no write can be built for, such as a malformed email with no source for the right
  one. Nothing is written.
  - Correct the CRM by hand, then **Dismiss** the finding. It isn't reported again.
  - For an email shared by different people, the finding's page has a **Keep on …** button for each person.
    Your choice becomes a proposal that clears the others' email.

#### Pages

| Page | What it shows |
|------|---------------|
| Proposals | Everything waiting for a decision, grouped and filtered by type of change |
| All locations | Every community and every Maplecrest account, in four outcomes: confident match, match that needs a fix, no CRM account yet, no longer on the website |
| Resolve | Settles an account Maplecrest no longer lists (closed, sold, or still Maplecrest). The choice becomes a proposal to approve |
| Check the CRM | Read and write modes. Every field of the CRM that differs from the starting copy, marked *written by the app* or *changed outside the app*, and every value the app wrote that the CRM no longer holds |
| Changes since … | Simulate mode. Every change in the simulated CRM, field by field, compared with where the simulation started |
| Findings | Problems no proposal can settle |
| Audit log | Every write, with its before and after values, and every rejection or dismissed finding with its reason |

#### Modes

Switch modes in the app's header. "Live" below means the website and CRM that `SITE_URL` and `CRM_API_URL` point
at (the bundled mock, in the quick start), as opposed to the simulation's local copy.

| Mode | What Approve does |
|------|-------------------|
| read | Nothing: Approve is disabled. The app reads the live website and CRM |
| simulate | Writes to a local copy of the CRM API inside the app, through the same code a real write uses. Each simulation starts from a fresh read of the live CRM (reads only). **Reset simulation** starts over, and **Rehearse: approve ALL in the simulation** approves every pending proposal at once to show the end state |
| write | Writes to the CRM at `CRM_API_URL`: the bundled mock CRM by default, whose changes are kept in `data/mock_crm/` between runs. Available for the bundled mock; for any other CRM it needs `MAPLECREST_WRITES_ENABLED=1`. Switching to it needs the word WRITE typed in, the banner turns red, and each Approve asks once more. The app never starts in write mode |

Every form remembers the mode its page was opened in. If the app has switched mode since, the click is refused,
so a simulation page can never act on the live CRM.

### 3. Run it daily

Run the schedule on the computer that runs the app: the two share one database, so decisions carry over between
runs. The schedule only proposes; it never writes.

| System  | File in `schedule/` |
|---------|---------------------|
| Linux   | `crontab.example`: add the line with `crontab -e` |
| macOS   | `macos-launchd.plist`: the steps are inside the file |
| Windows | `windows-task.txt`: one `schtasks` command |

In each file, replace `/path/to/maplecrest-crm-sync` (on Windows, `C:\path\to\maplecrest-crm-sync`) with the
real project folder.

A GitHub Actions schedule is not suited to the daily job. Its machines are thrown away after each run, and would
lose the database that stops a second run from proposing decided items again.

## How it decides

The rules and their reasons are in one file, `maplecrest/rules.py`, which the app also shows.

- **Matching:** the address decides: street number, street, state, and zip or city. A similar name counts only
  when the state and the zip or street number also agree, and such a match carries a warning to check it.
- **Change of ownership:** an account under the wrong parent with lifetime revenue above
  zero **and** outstanding accounts receivable above zero is left exactly as it is. A new account is created
  under Maplecrest, and `chow_current_account` on the old account points to it. Otherwise the account is
  re-parented directly. The outcome is checked again just before writing.
- **Duplicates:** one account survives. The order is: under Maplecrest, then has revenue or receivables, then
  under a brand Maplecrest acquired, then phone matches the website, then exact address text, then lowest id.
  The others get `duplicate_of_account` set to the survivor and status Inactive, and their contacts move to the
  survivor. A copy with both revenue and receivables is never made Inactive.
- **No CRM account yet:** an account is created under Maplecrest from the website's details. Revenue and
  receivables are never sent.
- **No longer on the website:**
  - If another owner's account is at the same address, the old account is linked to it. The change of
    ownership rule decides how.
  - Otherwise the account is set to Needs Review, with a note, because there is no evidence it closed.
  - An account with billing history is not touched at all; it waits for a person's decision in **Resolve**.

### Safety

- **Writes need write mode:** the app starts in read mode, write mode needs a typed confirmation, and the CRM
  client refuses to write to anything but the simulation's local copy unless write mode is on. For a CRM other
  than the bundled mock, write mode also needs `MAPLECREST_WRITES_ENABLED=1`. The daily `run` never writes.
- **Re-runs are safe:** each proposal has a fingerprint of its writes, and decided fingerprints are never
  proposed again.
- **Checked before any write:** every value is checked against the CRM's rules before the first write. Every
  account the proposal touches is then read again. If a value changed since review, or the change of ownership
  outcome flipped, the proposal is blocked and nothing is written.
- **Created accounts are recorded at once:** a retry reuses the account instead of creating another.
- **Notes are only added to,** never overwritten. Every write, with its before and after values, is in the audit
  log.

## Tests

```bash
.venv/bin/python -m pytest -q
```

The tests run offline on their own data (`tests/data/`, a saved copy of a placeholder website and CRM), and make
no request to any server: every test runs isolated, with writes off, whatever `.env` says. They also run on every
push to GitHub, on Windows and Linux with Python 3.11 and 3.14 (`.github/workflows/ci.yml`). macOS is not in
that matrix because GitHub has few macOS machines; every macOS run that did start passed.

## Layout

| Path | What it is |
|------|------------|
| `maplecrest/` | The pipeline: scraper, matcher, classification, change of ownership rule, resolve, apply, storage. Everything specific to the Maplecrest website is in `maplecrest/site.py`; the rules and their reasons are in `maplecrest/rules.py` |
| `app/` | The review app |
| `mockserver/` | The bundled mock website and CRM API with placeholder data: `python -m mockserver --port 8001` |
| `install.py`, `run-app.*` | The guided setup, and the start file for each system |
| `schedule/` | The daily schedule for each system |
| `snapshots/` | Copies pulled from the website and CRM: the starting copy and the newest 5. Not in git |
| `tests/` | The tests |
| `tests/data/` | The placeholder dataset the tests run on: a saved copy of the website and the CRM |
| `data/` | Local databases: proposals, decisions, audit log, simulation. Not in git |
