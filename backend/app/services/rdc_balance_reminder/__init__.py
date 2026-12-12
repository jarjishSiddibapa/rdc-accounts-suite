"""RDC Customer Balance Reminder: one reminder mail per customer group, built live from the Oracle ERP.

A port of the desktop app "RDC Payment Reminder V2" (payment-reminder-v2-rdc), reworked:

* customers are picked by searching the ERP (name, code or group, a few letters are enough) or from a saved
  list; an uploaded Excel of customer codes still works;
* the ERP is read only for the chosen customers, on parallel connections (the desktop app read the whole
  ageing every time - about a minute - and filtered it afterwards);
* a customer with no customer group in the ERP gets a reminder of its own (the desktop app dropped them);
* the as-on date ages the open items to that date; a date in the past takes the balances as they stood then,
  from the receivables ledger, the same way the suite's other ageing reports do;
* the attachment is a designed PDF statement per group, drawn by Chromium; the mail body is an
  Outlook-safe HTML summary; every run keeps an Excel workbook of what was sent.

Modules: ``directory`` (customer search), ``erp`` (the queries), ``build`` (the figures), ``render`` (mail and
PDF), ``workbook`` (the Excel), ``sender`` (SMTP), ``lists`` (saved customer lists), ``input_sheet`` (Excel
upload).
"""
