"""RDC Sales Invoice Generator: GST sales invoice PDFs made straight from ERP data.

The desktop version fills a Word template and exports it through Word. The web version offers two ways: it draws the
same invoice itself (PyMuPDF, render.py - no Word, no Excel and no other installed software needed; the default), or it
lets Word make the pages exactly as the desktop app does (word_render.py + word_worker.py, an option that needs Word).
"""
