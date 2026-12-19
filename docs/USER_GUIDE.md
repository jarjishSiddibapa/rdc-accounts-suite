# User guide

## Sign in

Open the server's LAN URL, enter your assigned email and password, and choose
an application from the dashboard. The sidebar can be collapsed with the
hamburger control; the layout adapts to smaller screens.

When an administrator creates your account you receive an email with your sign-in ID and a link to set your own
password (the link works once, for 7 days). Or sign in with the temporary password the administrator gives you: you
are then asked to choose your own before anything else opens. The same happens after an administrator resets your
password. Forgotten it? Use **Forgot password** on the sign-in page.

## Appearance

Use the sun or moon button to choose light or dark mode. An administrator
controls Christmas details for everyone, including the dashboard ornaments,
evergreen accents and sign-in decorations. Refresh the page to see a recent change immediately.

Brush across the ornaments or tap one to set it swinging. The desktop header
lights gently brighten and dim at different speeds. Turn on reduced motion in
your device settings to keep the Christmas details still.

[Try the interactive theme preview](explanations/christmas-theme.html)

## Reports

Upload the source files requested by the selected tool, complete the visible
date/month/year picker, and wait for validation or period detection to finish.
Pending MRN and Uninvoiced Expense PO period detection is mandatory: processing
remains disabled until it succeeds. Review mappings and missing-value prompts,
then generate/download the workbook or open the mail preview.

Report mail defaults are editable where the workflow permits. In the Unaccounted
workflow, one, two, or all three selected reports update the subject and body
automatically before sending.

### Where a row's Location comes from (Unaccounted, Pending MRN, Uninvoiced POs, Loans & Advance)

For each row the application first looks up the supplier (by its Supplier Number / Vendor Number) in the ERP. If the
ERP holds a region for that supplier, that region is the row's Location. Otherwise the Supplier Site / Vendor Site
Code mapping decides, as before. Only a row that neither knows is listed in the "mapping not found" popup. The report
log says how many rows took their Location from the ERP and how many of those differ from the site mapping. If the ERP
cannot be reached, the log says so and every row uses the site mapping.

A Location that has no Accounts Incharge yet (for example a region the ERP has just started to use, such as
RAJASTHAN) is asked for in the same popup: pick or type the incharge and press Save. It is stored under Mappings >
Location -> Incharge, where it can be edited or removed like any other row, and the next run no longer asks. This
applies to the Unaccounted, Pending MRN and Uninvoiced Expense PO reports and to the Mail tab. "Download anyway"
writes the report with a blank Accounts Incharge for those rows.

`HOME`, `OFFICE` and `TDS TAX Authori` are supplier sites like any other: a Location saved for one of them (from the
popup or under Mappings > Supplier Site Overrides) applies to all its rows. Only while none is saved does the
Unaccounted report give such a row the Location of the person who created it.

### Loans & Advance, IOCL, TDS Report Generator

Upload the Oracle ERP workbook and select the GL cutoff month and year. The
application proposes a filename in this form:

```text
Loans and Advance, IOCL, TDS, Other till Aug-26 as on 31.08.2026.xlsx
```

The `till` period follows the selected cutoff month. The `as on` portion uses
today's date in Indian Standard Time and is recalculated when an untouched
default is submitted. You may edit the filename before generating the report or
again before downloading it. The `.xlsx` extension is added automatically.
Characters that Windows does not allow in filenames are rejected with a clear
validation message.

The application key and URL remain `rdc-payables` for backward-compatible user
grants and bookmarks; only the user-facing name has changed.

### Ultrafine Creditors Ageing

Upload the fresh Tally workbook containing the TB and Bill Wise data. Leave
**Report as-on date** blank to detect it from the Tally period header, or choose
an exact date with the calendar picker; ageing is calculated through the
previous day. The output preserves live formulas and also includes cached
values so totals are visible immediately when the workbook opens.

If new vendors are detected, classify them in the result panel using searchable
existing Location, Vendor Type, and Vendor Sub Type suggestions, save each
mapping, and choose **Regenerate with updated mappings**. You can also download
the unresolved-vendor CSV. The Vendor mappings tab is the shared source of
truth for every user; archived mappings remain restorable.

### Ultrafine Trial Balance Formatter

Upload the raw Tally trial-balance workbook and choose **Format trial balance**.
The application detects the report period, reproduces the approved Ultrafine
letterhead and report structure, preserves the original ledger figures and
formatting, keeps the Opening, Debit, Credit and Closing figures exactly as Tally exported them,
adds the TB Balance formula column (Dr positive, Cr negative, with each ledger's side
read from that month's own figures where they prove it), highlights primary groups
in yellow and subgroup totals in orange, and downloads a date-based workbook.
Formula results are cached so totals are visible immediately without Excel COM.

The packaged central mapping contains all 202 ledger classifications proven by
the supplied June 2026 reference. If a later export contains a new ledger, the
workbook is still produced with an explicit provisional classification. Review
and save it in the result panel or the searchable **Ledger mappings** tab. An
edited or archived mapping remains centralized for every user and worker.

### RDC Sales Register Report

The register is mailed (by hand, or automatically on a mail schedule) as one Excel file per calendar month, with real
Excel dates in every date column. Each schedule - and each mail you send by hand - sets **The days the report covers**:

- **Automatic** - the month so far, through yesterday; through the first eight days of a month the whole of the month
  before as well.
- **Last month** - the whole of the previous month, worked out again for every mail.
- **A month or days I pick** - choose a whole month, or a first and last day. A report can cover at most one complete
  month plus the first eight days of the next (never past yesterday); anything longer is refused with the latest last
  day allowed.

### Ultrafine Cashflow Generator: mail schedules

Open **Mail schedules** in the Cashflow Generator. Like the other report mailers, the cashflow can have any number of
schedules, each with its own days and times, recipients, sender, wording and month. Every mail first rebuilds the
cashflow of its month from the stored bank lines and the mappings as they are at that moment, lays the Summary out as the
table in the mail, and attaches the workbook. A schedule's **month** is:

- **This month** - the month the mail goes out in, up to the last bank line stored.
- **Last month** - the month before the one the mail goes out in, worked out again for every mail.
- **A month I pick** - one fixed month (never one that has not started yet), for a one-off pack.

**If a bank line is not mapped yet**, a schedule either holds the mail (the default for a new schedule, so a cashflow
with lines missing is never mailed on its own) or sends it anyway, with those lines highlighted in the workbook and
left out of the table. A held mail is shown in the schedule's send history with the reason. A month with no bank lines
yet is held the same way. **Send now** on a schedule previews its mail and sends it only when you confirm, and can use
another month for that one mail; **Regenerate & mail** on a month under Upload and months still mails that one month by
hand.

### RDC HSBC Tradepay CSV Generation

1. **File code.** Pick or type the location (2 or 3 letters, for example `HYD`). The series number is given
   automatically, producing a code such as `RDCCHYD01`; it cannot be typed. Each code is used once.
   Fields marked `*` on the page and in the Excel template are required.
2. **Payments.** Choose **Download Excel template**, fill vendor code, invoice number and amount (net of TDS), and
   **Upload filled Excel** (it replaces the rows on the page). You can also type the rows, or copy those three columns
   in Excel and paste them into the first box. Then choose **Fetch details from ERP**.
3. **Check and download.** Check the party name, city, description and bank account of each payment.
   - Red lines need your action, for example choosing one of a vendor's bank accounts. If the ERP holds a wrongly
     typed account number or IFSC, correct it in the ERP and fetch again, or leave that payment out.
   - Amber lines are warnings: read them and tick that you have checked them. Grey lines only explain how a value was
     filled.
   - Use **Need your action** and **With warnings** to see just those payments.
   - An account can be typed only when the ERP holds none for the vendor.

If you correct a row in step 2 and fetch again, the bank accounts you chose and the names you edited are kept.

Upload the file to the bank exactly as downloaded: opening and saving it in Excel can damage long account numbers. If a
file was not uploaded, remove it under **Files made**; its file code becomes free again. An administrator sets the HSBC
ID (cell E1 of the template) on this page once.

### RDC Sales Invoice Generator

Makes the GST sales invoice PDFs of the invoices you choose, and a status report that says which are ready to send.

1. **Which invoices?** Fill any of the three (every invoice that matches is made once):
   - **Tax invoice numbers**: typed, pasted, or an Excel list (**Choose an Excel list**; **Download input format** gives
     the layout; `.xlsx`, `.xlsm` and `.xlsb` work).
   - **Customer codes**: every invoice of those customers.
   - **Customer names**: type a few letters and pick a customer from the suggestions (that customer only), or press
     Enter to use what you typed as a name: all its words must be in the customer's name, and `*` stands for any text
     (`ABC*` starts with ABC, `*cement*` contains cement). The names come from the ERP and are refreshed once a day;
     **Refresh now** under the box copies them again.
2. **Invoice dates.** From and To (the ERP invoice date) apply to every way of choosing, including a listed number.
   Any period can be chosen; only the number of invoices per run is limited.
   Customer choices make invoices only, not credit or debit memos.
3. **Who makes the PDF pages?** Leave **Drawn by this program** (fast, up to 3,000 invoices a run), or choose **Microsoft
   Word** to have the pages made exactly the way the desktop app does (slower, about 40 invoices a minute, up to 600 a run,
   one such run at a time: a second one waits and says so). Word is greyed out with a reason when it is not set up on
   the server.
4. **Check what will be made** shows who each name matches, how many invoices that is, and entries that give nothing.
   **Make the invoices** starts the run (up to 3,000 invoices at a time); when it is done **Download the invoices
   (zip)** holds the PDFs (by customer code) and `Invoice PDF status.xlsx`, or take **Status report only**. Download
   when the run ends: the files are kept on the server only for the time the administrator set for temporary files
   (30 minutes by default).

In the status report **Yes** means the PDF passed the checks. Read **Remarks** before sending anything marked **Check -
see remarks** (for example a delivery challan, or an e-invoice number that does not belong to the invoice) or
**Incomplete - do not send**. Sheet **Not generated** lists what was left out and why, and **SQL queries** the exact
queries used. An invoice with several deliveries gets one combined file in `full-copies (multi-delivery)`. The PDFs are
drawn from ERP data: they are not signed copies, and files attached in ERP are not copied.

### DMS Invoice Downloader

Downloads the documents of a list of invoice numbers from the DMS (KRYSTAL), with a report.

1. **DMS sign-in.** Your DMS ID and password (the DMS address is fixed: https://dms.rdc.in/). The run signs in, and
   always signs out at the end by itself, also after a cancel or an error. Tick **Remember my DMS ID and password for
   next time** (or press **Save sign-in**) and the next time the ID is filled in and the saved password is used: leave
   the password box empty, or type a new one to replace it. The saved password belongs to your suite account only, is
   kept encrypted on the server and is never shown; **Forget saved sign-in**, or unticking the box before a run,
   removes it. The DMS allows one session per ID: sign out of the DMS in your own browser first, and do not sign in
   with the same ID while the run goes on.
2. **Invoice list.** **Download input format** gives the Excel layout: one invoice number per row in column A, and
   optionally the vendor name in column B. A list without headings also works (the first column is read). Up to 1,000
   invoices per file; `.xlsx`, `.xlsm`, `.xlsb` and `.csv` work.
3. **Download the invoices.** Each number is searched in the DMS and a document is kept only when its Invoice Number
   field is that number (capitals, spaces, doubled slashes and leading zeros do not matter; the report says when the
   DMS writes it differently, for example 001293 for 1293). **Download the files (zip)** holds every downloaded file
   and the report; **Report only** gives just the report.

Statuses in the report: **Downloaded**; **Not found in DMS**; **Not downloaded - several documents** (more documents
than "Documents per invoice" have the number, for example 001 from many vendors: put the vendor name in column B and
run it again); **Download failed** (with the reason). One run goes at a time on the server; a second one waits.

**Vendor list.** A list whose headings have a GSTIN and/or a vendor name but no invoice number column (for example
"Supplier's GSTIN", "Supplier's Legal Name", "Invoices required") is read as a vendor list; the page says which kind
it found. Each vendor is searched in the DMS by GSTIN and by name (the whole name as a phrase and its first two
words, and its first word alone when those find none of its documents). A document is kept when the DMS finds the GSTIN in it, or
when its Vendor Name in the DMS is the vendor's name read loosely: Private/Pvt, Limited/Ltd, Company/Co and M/s are
ignored, short forms such as Engg, Inds, Intl count as the full word, spaces and punctuation do not matter, one typing
slip in five letters is allowed, and a shortened form of at least two words is accepted.
"Invoices required" says how many: **All invoices** (or blank) downloads all of them; **Sample invoices 5 for each
F.Year** downloads 5 spread over each financial year (April to March) by the document's date in the DMS. Financial
years written in the list (such as 21-22, 22-23) limit the run to those years. The zip has one folder per vendor,
named "Vendor name - GSTIN". The report's Vendors sheet gives, per vendor, how many of its documents the DMS holds,
the names they are under in the DMS (with counts, so a match under another name shows), how many per financial year,
how many were downloaded per year, what was searched, and notes; the Documents sheet lists every file with its DMS
date, financial year, Vendor Name in the DMS, whether that is the same name as your list or another one (highlighted),
and why it was taken as the vendor's. Statuses: **Downloaded**, **Partly downloaded**, **Not found in DMS**, **None in
the years asked**, **Download failed**.

### RDC HUNDI number & Party Name Separator

Fills in the bank statement itself: on every NEFT and FT row, the party name goes into **Bank Party Name** and the
HUNDI number into **ERP Doc No**, both read from the row's **Transaction Description**.

1. Upload the HDFC statement exactly as downloaded (`.xls`), or saved as `.xlsx`. The three columns are found by
   their headings, on the first sheet that has a Transaction Description column (choose another sheet in the
   **Sheet** box when several have it). **Download input format** shows the layout with made-up rows.
2. A progress bar shows each step (opening, splitting, writing row x of y, saving) with **Cancel**. The result
   then shows how many HUNDI numbers were filled, the NEFT, FT and other rows, and the filled rows
   with their row number in the statement. **Download the filled statement** gives the same statement as `.xlsx`
   (named "<your file> - HUNDI filled.xlsx"): every sheet, cell, date and format as it was, with the two columns
   filled. The bank's misspelt heading "Bank Pafrty Name" is written as **Bank Party Name**. When a statement has
   no Bank Party Name or ERP Doc No column, it is added after the last heading.

What is filled (the fields are separated by " - "):

- **NEFT** - IFSC - bank reference - **HUNDI** - account - **party name**: the HUNDI is the 4th field.
- **FT** IFSC - 10-digit bank reference - **HUNDI** - account - **party name**: the HUNDI is the 3rd field.
- The party name is everything after the account number, so "... LIMITED - CHN" stays whole.
- A NEFT line with only five fields (a refund or direct credit: no HUNDI field) gets the party name only; ERP Doc No
  stays empty, and the page says why.
- Every other row (RTGS, IMPS, ACH, cheques, `FT-...` transfers) is left exactly as it was.
- The file comes back as `.xlsx`, also for an `.xls` upload; Excel opens it the same way.

### RDC Bank Reco Application

The RDC General Ledger Reconciliation (Manish sir's reco script), straight from the ERP, for one bank or for all of the
company's banks at once. The page has tabs; the first one open is the **Dashboard** when one has been generated,
otherwise **Run a reconciliation**.

**Dashboard tab.** Shows the last Dashboard that anyone generated: when and by whom, the totals, the bank-by-bank table
(balance as per ERP, cheques issued but not clear, receipts remitted, receipts and payments in bank not in ERP, closing
balance, balance as per bank statement, control total) and a short summary for every bank.

*Chq Issued but not clear / Negotiable* and *Receipts Remitted* are the ERP's own figures: every payment and receipt
still open (not reconciled) in the ERP on the cut-off date. If the bank statement shows the bank has already cleared one
of them, it still counts there, is marked with the date the bank cleared it, and makes up part of the control total
until it is reconciled in the ERP (the bank's summary says how much).

- **Company-wide reco (Excel)**: one workbook for the whole company. It has the Dashboard, a **Bank status** sheet (each
  bank's status, control total and warnings), and one sheet per Dashboard column listing **every open item of every
  bank** behind it: *Chq issued not clear*, *Receipts remitted*, *Receipts in bank not in ERP*, *Payments in bank not in
  ERP*. Each bank has its own subtotal, which equals its figure on the Dashboard, and there is a total for all banks.
  Anyone with the app can download it at any time, until the next run replaces the Dashboard.
- **Dashboard only (Excel)**: the Dashboard table and the bank summaries, without the item lists.
- Right after a run, the person who ran it also gets each bank's own workbook and **All bank reports (zip)** (kept for
  24 hours); the zip includes the company-wide workbook.

The Dashboard stays on the site, for everyone, until the next one replaces it. A closing balance that was typed in (see
below) is marked "typed in".

**Bank statements tab.** Statements are kept per bank, so first **choose the bank** from the list; that bank's own panel
opens. It shows what is stored (lines, from and to dates, opening and closing balance), warns when the running balance
shows that a stretch is missing ("upload the statement that covers it"), and lets you **add statements**: drop or
choose **several files at once**, in any order. A line already stored is not stored twice, so overlapping files are
fine. A file the bank's layout cannot read is refused with the reason, and the others still go in. Each upload is listed
with who uploaded it and when. **View** opens the stored lines (search, 50 per page; for one upload it shows what that
upload added), and **Forget** removes one upload's lines.

**Run a reconciliation tab.**

1. **Banks**: *Company-wide* takes every active bank, or choose the banks yourself.
2. **Period**: **To date (cut-off)** is the cut-off, picked in the calendar (it starts on the last day of last month; it
   cannot be after today); statuses are as on that date and the period is the one it falls in. **Leave the from date
   empty** for the usual full reconciliation: everything since the cash book began, the script's own result. Give a
   from date to list only lines dated on or after it (up to the cut-off). The two reconciled sheets then list
   statements from that date instead of from the period start. The General Ledger balance is always the full balance on
   the cut-off date, so with a from date the DIFFERENCE stays open by any older outstanding lines: the page says so,
   every sheet names the from date, and the file name reads "- from <date> to cut-off <date>".
3. **Statements and closing balances**: for each bank, the **stored statement's closing balance** on the cut-off date is
   used first. A bank with no statement for the period has an **optional box** where you can type its closing balance
   (commas are fine; negative for an overdraft); left empty, that bank is reconciled on its ERP side only. A typed
   figure is never used for a bank that has a statement.
4. **Run**. The progress bar shows the % done, which ERP queries are running and the time left; **Cancel** stops it.
   When it finishes, the Dashboard tab opens with the new Dashboard.

**Manage banks tab (administrators).** One list of every bank. Each bank has a switch: **on** puts it in the
company-wide report and the bank lists, **off** leaves it out (its statements stay stored). **Edit** changes its name,
ERP GL code, ERP account and the layout used to read its statements. Below the list are **the other bank accounts in
the ERP** that are not on the list yet: **Add** puts one in the reports straight away (read as "Any other bank"; use
Edit if it needs another layout). **Add a bank by hand** is for a bank that is not in the ERP. The search box narrows the
whole list by name, GL code or account number. A bank marked "No ERP GL code yet" needs it set under Edit before it can be
reconciled.

Each bank's workbook has the script's reconciliation sheets with the same rows, amounts and totals, and no "SQL
queries" sheet.

**Bank transfers.** Transfers between the company's own banks are recognised from the ERP's own transfer register (the
list behind the "Interbank Transactions" report: transfer number, date, amount, status, source bank, destination bank,
narration), not from the words "Bank Transfer". A journal line is a transfer when it carries a transfer number, or when
it equals an unlinked transfer in amount, direction and date (and no other line does). The **Bank Transfer** sheet then
shows, for every line, the transfer number and date, the direction (In / Out; "reversing line" for a line that undoes
a leg), the from and to bank accounts, the transfer narration and status, and how the line was identified. With a bank
statement, a transfer's bank line is matched by amount and date, using the transfer number or the other bank's account
number in the bank narration to tell look-alike transfers apart; the statement sheets name the transfer
("Bank transfer 7365: HSBC TO CC"). An unmatched bank line with the same amount as a transfer of the register (for
example one not yet settled) carries a note on **In bank not in ERP**.

## RDC Customer Balance Reminder

Sends customers a statement of what they owe, read straight from the ERP (read only). No Excel file of customer codes
is needed.

1. **Who to remind.** Type part of a customer name, group or code and pick from the list. Pick a **whole group** for one
   combined reminder. **Paste codes** takes a column of codes copied from Excel. **Save as list** keeps the picks (with
   their extra Cc) under a name that everyone with this application can load again.
2. **Options.** The **as on date** (today or earlier), a **Cc on every mail**, one mail per group or per customer, and
   whether each customer's own PDF is attached beside the group statement.
3. **Build preview.** Nothing is mailed. Each reminder shows its net outstanding, overdue amount, To, Cc and any notes
   (no e-mail in the ERP, an inactive account, a sales person who has left). The first row is open already: an open
   row shows a small picture of the first page of its PDF (click it to read the whole statement), lets you change To
   and Cc, see the mail exactly as it will go, or download the statement. **Excel** and **PDFs (zip)** download
   everything.
4. **Send.** Tick the reminders and press **Send**, then confirm. **Test to me** sends one reminder to your own address
   only, marked [TEST]. A preview can be sent once; build a new one to send again. A preview is kept for a day.

**How the figures are worked out.** To is the customer's e-mail in the ERP; Cc is the sales person's e-mail from HR
(and any Cc you add). Outstanding is the open invoices, credit and debit memos; unapplied receipts are shown
separately and taken off to give the net outstanding. Days are counted from the invoice date; an item is overdue when
those days are more than the customer's payment term. For an earlier date the balances are the ones that stood on
that date. A reminder with nothing to collect is shown but not ticked. If the PDFs of a group are too large for one
Gmail message, the group statement (which lists every item) goes alone.

## Credit line

Every page ends with "Made with love by Jarjish", with a pink heart. An administrator can add collaborators to an
application under **Users → Application catalogue**: type first and last name, with a comma between people, and press
Enter. That application's pages then read "... by Jarjish & First Last, First Last".

## IOCL monitor

Assigned users can select **Ultrafine IOCL Balance Monitor**, choose **Check
balance now**, and review the check and notification tables. The page shows
monitoring status, current balance, last/next check, delivery status, filters,
and pagination. Configuration and credentials are intentionally administrator-
only.

## Ultrafine Invoice Booking Tracker

Assigned users can choose **Check tracker now** at any time. The page has
these tabs:

- **Tracker**: the summary and the **Latest tracker** table, which matches the
  table used for the next scheduled email (mailed as a styled HTML table in the
  message body, with no Excel attachment).
- **Send mail**: send the latest tracker to anyone.
- **History**: every check and every mail. **Per-location results** on a
  successful check shows the pending breakdown, responsible person and every
  location.

A later failed attempt does not erase the last complete snapshot. **Cancel**
stops a running check between two DMS pages, signs out of the DMS and records
nothing.
Only two DMS statuses count as pending, matched case- and whitespace-
insensitively: **Pending for approval** and **Submitted to accounts**. Every
other status - Booked, Rejected, or anything else - is excluded from the
count. Manual checks never send the daily scheduled mail.

The daily schedule, DMS credentials, recipients, sender, templates, and work-
queue mappings are administrator-only. A scan is all-or-nothing: if even one
queue cannot be fully paginated, no partial tracker email is sent.

If a manual update finds the shared DMS ID already active, the page says so
directly. Wait for that DMS user to sign out and try again; other technical
failures continue to use the normal safe support message for regular users.

## If something fails

Regular users see `We have encountered an issue, please contact Jarjish 🥲`
for failures; administrators retain the technical details needed to diagnose
them. Retry after correcting any clearly identified input validation. Do not
refresh or close a tab during a cancellable report unless you intend to abandon it. For
server, Oracle, SMTP, or scheduler issues, contact the administrator with the
timestamp and the visible job/error identifier; never send passwords or session
files in a ticket.
