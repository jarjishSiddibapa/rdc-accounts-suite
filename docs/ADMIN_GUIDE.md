# Administrator guide

## Users and access

Open **Users** to create accounts, optionally provide first/last names, assign
the administrator or user role, activate/deactivate accounts, archive users,
reset passwords, and grant application access. Email is required and unique.

Creating a user emails them (from the system email) their sign-in ID, the address of the suite and a link to set their
own password, valid for 7 days and usable once. The password you type is only a temporary one and is never emailed:
give it to them yourself if they do not use the link. Whoever signs in with a temporary password, whether from a new
account or an administrator reset, must choose their own before anything else in the suite opens. If the system email is
not set up, or the mail cannot be sent, the account is still created and the page tells you so. Set `APP_BASE_URL` in
`.env` so the link carries the address users really open.

Use the search, role/status filters, and pagination for larger directories.

## Central mappings and defaults

Mapping pages are the central source of truth. Existing values appear as
searchable suggestions while typing, but a new value can still be entered when
appropriate. Exclusions and other growing lists use tables with search and
pagination. Mapping workbook import/export is intentionally retired.

The Ultrafine Creditors Ageing tool starts with all 208 mappings from the
reference desktop application. Its Vendor mappings tab supports search,
type-ahead reuse of existing classification values, additive entries, edits,
soft archive, and restore. Startup seeds only natural keys that have never
existed, so administrator changes always take precedence over packaged data.

The Ultrafine Trial Balance Formatter starts with the 202 ledger natures and
six subgroup-total decisions verified against the supplied finished report.
Its searchable Ledger mappings tab supports add, edit, soft archive, and
restore. Startup adds only missing normalized ledger keys; it does not overwrite
an administrator's classification or implicitly revive an archived row.

Email administration controls the default sender/recipients and templates used
by the report applications. Users can edit a compose screen when the workflow
allows it, but defaults remain centralized.

The catalogue label **Loans & Advance, IOCL, TDS Report Generator** uses the
stable internal key `rdc-payables`. Do not rename the key or route: existing
application grants and saved links depend on it. The display-name migration is
label-only and does not alter mappings or permissions.

## IOCL monitor

The IOCL monitor has one shared configuration owned by administrators:

- encrypted portal username/password and optional Playwright session;
- one dedicated sender email and app password;
- morning mail time, recipients, subject, and body;
- automatic-check interval;
- alert starting balance, repeat interval in minutes, recipients, subject, and body.

Regular users can check the balance and review the complete check/notification
history, but cannot see or change credentials, recipients, templates, or rules.
Confirm the sender is ready before relying on scheduled delivery.

## Invoice Booking Tracker

Administrators have two more tabs. **Settings** holds the DMS sign-in, the daily
mail and (folded away) the mail wording; one **Save settings** button stays at
the bottom of the screen and says whether there are unsaved changes. **Work
queues** holds the queue list, where every change is saved straight away.

The tracker has one shared administrator-owned configuration: encrypted DMS
credentials and optional browser session, one dedicated sender, exact IST send
time, To/Cc, subject/body templates, an optional signature, and centralized
location-to-work-queue mappings. The body supports `{date}`, `{total_pending}`,
`{location_count}`, and `{tracker_table}`; the subject supports every
placeholder except the HTML table. The **Signature** field is appended below
the table on every scheduled and test mail - leave it blank for none.

Only two DMS Accounting Status values count as pending: **Pending for
approval** and **Submitted to accounts**. The web app shows the breakdown
between the two per location; the mailed table shows only the combined total,
matching the original manual tracker's format exactly (no Excel attachment -
the styled HTML table in the mail body is the sole deliverable).

Mappings are seeded additively from `hitanshi.docx`. Search and edit them under
**Work queues**; pause a queue with **Active**, or archive/restore it. Never edit
these tables directly or reintroduce mapping import/export. Before enabling the
schedule, use **Check tracker now** and confirm the per-location record/page
counts, then send the test mail only to your own administrator address.

The **Latest tracker** table (on the **Tracker** tab) is the same complete
snapshot used for scheduled mail. A later failed check does not replace it. The
scheduled check and mail run only while **Check the DMS and mail the tracker
every day** is ticked and saved; otherwise the summary shows **Daily mail: Off**
and administrators see a warning.

The DMS portal permits only one active session for this ID. The scheduled run
explicitly logs out after its complete scan so it does not block staff arriving
later. A manual run made while a person is already signed in records the check
as failed and shows an “account already logged in” state; it never attempts to
force that person out.

## RDC Sales Invoice Generator

- **Invoice pictures (once per server).** The logo, company seal, signature and certification logos are not in Git (the
  repository is public). On the page an administrator chooses **Read the template** and picks the
  invoice template file of the desktop app (`RDCPGSTBATCHREPRINT_V.2.2N_PRD ... .rtf.doc`), or without the page, on
  the server: `python -m app.services.sales_invoices.assets "<template file>.rtf.doc"` (run in `backend`, with the
  venv). Either way the pictures are kept in
  `backend/data/sales_invoice_assets/` (never committed, so repeat this on the demo and the production server, and keep
  that folder in backups). Until then nobody can make invoices the drawn way. Once done, users never see any picture setup (an administrator sees one quiet line). The same step also keeps a copy of the
  template (`template.rtf.doc` in that folder), which the Microsoft Word way needs: servers that already read the
  pictures must read them once more.
- **Microsoft Word way (optional, Windows only).** Users can choose who makes the PDF pages: **Drawn by this program**
  (the default, needs no Word) or **Microsoft Word** (the desktop app's way, the pages are the same as the desktop
  app's). Word needs Microsoft Word installed on that server and the stored template; otherwise the option is greyed out
  with the reason. Word is started hidden, privately, by a separate worker process: it never touches a Word a person has
  open, only one Word run goes at a time on a machine (others wait and say so), up to 600 invoices per run (about 40 a
  minute), and a Word that hangs is ended and restarted by itself. After a cancel, a crash or a restart of the web
  app, no Word is left behind (the worker ends its own Word when the web app is gone, and the next run sweeps strays).
  Use the drawn way for large runs. Word has not been tried on the demo or production server: try one run there first. It needs `pywin32` and `psutil`,
  which `start_all.bat` installs from `requirements.txt` with the other libraries.
- **Customer names.** The list of ERP customers (about 45,000) is copied into the suite database once a day by the
  scheduler and whenever someone presses **Refresh now**. If the ERP cannot be reached the old list stays in use and the
  page shows the last error.
- **Font.** Invoices are drawn in Calibri, read from the Windows fonts folder (a Windows server has it). Without it the
  invoice is still made, in Helvetica, and its lines can wrap differently.
- A finished run's zip and report are temporary files: they are removed after the scratch-cleanup time set under
  System maintenance (30 minutes by default), so users download them when the run ends. A run in progress keeps its own
  folder fresh and is never cleaned.
- Runs use the ERP's shared big-read allowance (`oracle-gst`), so they wait for other large reports instead of running
  beside them. The default drawn way needs no Word, Excel or other installed software.

## DMS Invoice Downloader

- Give users the app under Users and access. Each user signs in with their own DMS ID on the page; nothing is
  configured on the server. The DMS address is fixed to `https://dms.rdc.in/` (users cannot change it; the
  environment variable `DMS_DOWNLOADER_URL` exists only to point tests at a stand-in).
- It signs in with Playwright's Chromium (already used by the Invoice Booking Tracker) and always signs out, also
  after a cancel or an error, so the ID is free again. An ID that is signed in elsewhere is refused by the DMS; the
  page says so. Runs go one at a time (job resource `dms-portal`).
- A watchdog limits every browser step (4 minutes for starting and signing in, 3 for a search or download). A Chromium
  that dies without Playwright noticing used to leave a run waiting for ever; now the stuck browser is ended, the run
  stops with "the browser on the server stopped" and keeps the rows already done in its report.
- A user may save their own DMS ID and password (table `dms_downloader_logins`, one row per suite user, the password
  encrypted with the server key, never sent back to a browser). Forgetting it deletes the row. Rotating the server key
  makes saved passwords unreadable: users then type the password once more. The zip and report are temporary files,
  removed after the scratch-cleanup time.

## RDC HUNDI number & Party Name Separator

- Give users the app under Users and access; nothing else to configure. The statement is filled by a background
  job with a progress bar and Cancel (no ERP or other connection, no Excel needed on the server). The upload is
  deleted as soon as the job ends; the filled statement (`.xlsx`) is kept for the user for 24 hours under
  `data/scratch/hundi-separator/<user id>/`. Up to 200,000 rows per file.

## RDC Bank Reco Application

- Give users the app under Users and access. It reads the ERP (read only) with the suite's `ORACLE_*` settings, as a
  background job sharing the ERP job slots (`ORACLE_GST_JOB_CONCURRENCY`). Nothing to configure; no Excel needed.
- The workbook is kept for 24 hours in `data/scratch/bank-reco/`; the step timings that drive the time-left
  estimate are in `data/bank_reco_timings.json` (safe to delete). The bank-account list is read once per 10 minutes.
- **Manage banks** (administrators only) holds the bank list: name, GL code, ERP account, active flag and the statement layout used to
  read that bank's files. Changing a layout affects only files uploaded afterwards.
- Statements are stored line by line in the database (tables `bank_reco_statements`, `bank_reco_statement_lines`), with
  the uploader's name; any user of the app can view the lines, **Forget** removes one upload's lines.
- The last generated Dashboard is stored in `bank_reco_dashboards` (the latest 10 are kept) and shown to every user of
  the app, with an Excel download rebuilt from the stored figures. The open items behind it (for the company-wide
  reco workbook) are in `bank_reco_dashboard_details`, pruned with their Dashboard. Bank statements and dashboards hold bank data:
  they are part of the backups, so keep backups to the named recipients only.

## Christmas theme

Open **Admin → System maintenance → Appearance** and switch **Christmas theme**
on or off. Only administrators can change this setting. It applies to everyone,
including the sign-in page. Other open pages update on focus or within a minute
while visible. Each person keeps their own light or dark mode.

Until an administrator saves a choice, the theme is on in December (India time).
A saved choice remains in effect across months and restarts until changed again.
Changes appear in the audit log as `admin.christmas_theme`.

## Audit and maintenance

Use **Audit log** to search by user, API/action, status, or date. Use **System
maintenance** for backups and operational checks.

Under **System maintenance > Backup schedule**, *Email each new backup to* takes up to 10 addresses. Each backup, whether
the daily one or **Run backup now**, is then mailed to them from the system email as soon as it is made, as a zip (a dump
shrinks a lot). A backup too big to attach (about 18 MB zipped) is announced in the mail instead, and a failed backup
is mailed as a notice. **Send test email** checks the setup. A backup holds all the suite's data, including account
records, so only name people who should see it. Never delete rows directly in
MySQL; the application’s soft-delete and restore flows preserve history.

### Dev mode (test and development servers)

A test or development server usually runs on a copy of the real database, which carries the real portal logins, mail
settings and recipients. Tick **System maintenance > Dev mode** on such a server, before anything else. While it is on,
that server:

- starts no automatic IOCL balance check and no automatic invoice booking tracker check;
- sends no IOCL balance alert or daily balance mail, and no invoice booking tracker mail, even from a check started
  with the Check button;
- sends no scheduled report mail (one already queued is held, and its log says why);
- still makes the daily backup, but does not mail it.

A mail a person sends on purpose (a report mailed from its page, a test mail, **Run backup now**) still goes. Admins see a
banner on every page while dev mode is on. The setting is saved in `backend/data/dev_mode.json` on that server, not in
the database, so restoring a production backup does not turn it off, and it never reaches production. Every change is
in the audit log (`admin.dev_mode`).
