/** Every page by its address: App builds its routes from these, and pointing at a link starts the download early. */
export const PAGE_LOADERS = {
  '/login': () => import('@/pages/Login'),
  '/reset-password': () => import('@/pages/ResetPassword'),
  '/': () => import('@/pages/Dashboard'),
  '/settings': () => import('@/pages/Settings'),
  '/admin/users': () => import('@/pages/admin/Users'),
  '/admin/email': () => import('@/pages/admin/EmailAdministration'),
  '/admin/system': () => import('@/pages/admin/SystemMaintenance'),
  '/admin/audit-log': () => import('@/pages/admin/AuditLog'),
  '/tools/erp-converter': () => import('@/pages/tools/ErpConverter'),
  '/tools/rdc-payables': () => import('@/pages/tools/RdcPayables'),
  '/tools/unaccounted-transactions': () => import('@/pages/tools/UnaccountedTransactions'),
  '/tools/trial-balance': () => import('@/pages/tools/TrialBalance'),
  '/tools/gstr2b-combinator': () => import('@/pages/tools/Gstr2bCombinator'),
  '/tools/unapplied-receipts': () => import('@/pages/tools/UnappliedReceipts'),
  '/tools/ultrafine-balance-confirmation': () => import('@/pages/tools/UltrafineBalanceConfirmation'),
  '/tools/ultrafine-payment-reminder': () => import('@/pages/tools/UltrafinePaymentReminder'),
  '/tools/ultrafine-fse-reminder': () => import('@/pages/tools/UltrafineFseReminder'),
  '/tools/ultrafine-cashflow': () => import('@/pages/tools/UltrafineCashflow'),
  '/tools/gst-invoice-adder': () => import('@/pages/tools/GstInvoiceAdder'),
  '/tools/closing-period-report': () => import('@/pages/tools/ClosingPeriodReport'),
  '/tools/iocl-balance': () => import('@/pages/tools/IoclBalanceMonitor'),
  '/tools/invoice-booking-tracker': () => import('@/pages/tools/InvoiceBookingTracker'),
  '/tools/creditors-ageing': () => import('@/pages/tools/CreditorsAgeing'),
  '/tools/trial-balance-formatter': () => import('@/pages/tools/TrialBalanceFormatter'),
  '/tools/untagged-invoices-report': () => import('@/pages/tools/UntaggedInvoicesReport'),
  '/tools/debtors-reports-auto-mailer': () => import('@/pages/tools/DebtorsReportsAutoMailer'),
  '/tools/creditors-reports-auto-mailer': () => import('@/pages/tools/CreditorsReportsAutoMailer'),
  '/tools/rdc-sales-register-report': () => import('@/pages/tools/RdcSalesRegisterReport'),
  '/tools/unidentified-entries': () => import('@/pages/tools/UnidentifiedEntries'),
  '/tools/lc-stamper': () => import('@/pages/tools/LcStamper'),
  '/tools/hsbc-tradepay': () => import('@/pages/tools/HsbcTradepay'),
  '/tools/sales-invoices': () => import('@/pages/tools/SalesInvoices'),
  '/tools/dms-invoice-downloader': () => import('@/pages/tools/DmsDownloader'),
  '/tools/hundi-party-separator': () => import('@/pages/tools/HundiSeparator'),
  '/tools/iocl-reco': () => import('@/pages/tools/IoclReco'),
  '/tools/bank-reco': () => import('@/pages/tools/BankReco'),
  '/tools/rdc-balance-reminder': () => import('@/pages/tools/RdcBalanceReminder'),
}

export function preloadPage(path: string) {
  const load = (PAGE_LOADERS as Record<string, (() => Promise<unknown>) | undefined>)[path]
  // a failed early download is not an error: opening the page tries again and reports it
  void load?.().catch(() => {})
}
