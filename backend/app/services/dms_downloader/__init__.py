"""DMS Invoice Downloader: an Excel list of invoice numbers in, the matching documents from the DMS (KRYSTAL) out.

The run signs in to the DMS with the user ID and password typed on the page (the suite's Invoice Booking Tracker
sign-in), searches each invoice number, keeps only documents whose Invoice Number field is that number, downloads
them, signs out, and returns a zip with the files and a report that says found / not found / why for every row.
"""
