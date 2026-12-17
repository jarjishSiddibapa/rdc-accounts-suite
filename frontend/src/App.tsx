import { lazy, Suspense, useEffect, type ReactNode } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { AuthGuard, AdminGuard, AppGuard } from '@/components/AuthGuard'
import { AppErrorBoundary } from '@/components/AppErrorBoundary'
import { GlobalLoadingIndicator, LoadingNotice } from '@/components/LoadingNotice'
import { PAGE_LOADERS } from '@/lib/page-loaders'

const ShellLayout = lazy(() => import('@/components/ShellLayout').then((m) => ({ default: m.ShellLayout })))
const Login = lazy(PAGE_LOADERS['/login'])
const ResetPassword = lazy(PAGE_LOADERS['/reset-password'])
const Dashboard = lazy(PAGE_LOADERS['/'])
const Settings = lazy(PAGE_LOADERS['/settings'])
const Users = lazy(PAGE_LOADERS['/admin/users'])
const EmailAdministration = lazy(PAGE_LOADERS['/admin/email'])
const SystemMaintenance = lazy(PAGE_LOADERS['/admin/system'])
const AuditLog = lazy(PAGE_LOADERS['/admin/audit-log'])
const ErpConverter = lazy(PAGE_LOADERS['/tools/erp-converter'])
const RdcPayables = lazy(PAGE_LOADERS['/tools/rdc-payables'])
const UnaccountedTransactions = lazy(PAGE_LOADERS['/tools/unaccounted-transactions'])
const TrialBalance = lazy(PAGE_LOADERS['/tools/trial-balance'])
const Gstr2bCombinator = lazy(PAGE_LOADERS['/tools/gstr2b-combinator'])
const UnappliedReceipts = lazy(PAGE_LOADERS['/tools/unapplied-receipts'])
const UltrafineBalanceConfirmation = lazy(PAGE_LOADERS['/tools/ultrafine-balance-confirmation'])
const UltrafinePaymentReminder = lazy(PAGE_LOADERS['/tools/ultrafine-payment-reminder'])
const UltrafineFseReminder = lazy(PAGE_LOADERS['/tools/ultrafine-fse-reminder'])
const UltrafineCashflow = lazy(PAGE_LOADERS['/tools/ultrafine-cashflow'])
const GstInvoiceAdder = lazy(PAGE_LOADERS['/tools/gst-invoice-adder'])
const ClosingPeriodReport = lazy(PAGE_LOADERS['/tools/closing-period-report'])
const IoclBalanceMonitor = lazy(PAGE_LOADERS['/tools/iocl-balance'])
const InvoiceBookingTracker = lazy(PAGE_LOADERS['/tools/invoice-booking-tracker'])
const CreditorsAgeing = lazy(PAGE_LOADERS['/tools/creditors-ageing'])
const TrialBalanceFormatter = lazy(PAGE_LOADERS['/tools/trial-balance-formatter'])
const UntaggedInvoicesReport = lazy(PAGE_LOADERS['/tools/untagged-invoices-report'])
const DebtorsReportsAutoMailer = lazy(PAGE_LOADERS['/tools/debtors-reports-auto-mailer'])
const CreditorsReportsAutoMailer = lazy(PAGE_LOADERS['/tools/creditors-reports-auto-mailer'])
const RdcSalesRegisterReport = lazy(PAGE_LOADERS['/tools/rdc-sales-register-report'])
const UnidentifiedEntries = lazy(PAGE_LOADERS['/tools/unidentified-entries'])
const LcStamper = lazy(PAGE_LOADERS['/tools/lc-stamper'])
const HsbcTradepay = lazy(PAGE_LOADERS['/tools/hsbc-tradepay'])
const SalesInvoices = lazy(PAGE_LOADERS['/tools/sales-invoices'])
const DmsDownloader = lazy(PAGE_LOADERS['/tools/dms-invoice-downloader'])
const HundiSeparator = lazy(PAGE_LOADERS['/tools/hundi-party-separator'])
const BankReco = lazy(PAGE_LOADERS['/tools/bank-reco'])
const RdcBalanceReminder = lazy(PAGE_LOADERS['/tools/rdc-balance-reminder'])
const IoclReco = lazy(PAGE_LOADERS['/tools/iocl-reco'])

function ScrollToTop() {
  const { pathname } = useLocation()
  useEffect(() => {
    window.scrollTo({ top: 0, behavior: 'auto' })
  }, [pathname])
  return null
}

function PageLoading() {
  return (
    <main id="main-content" className="grid min-h-[70vh] place-items-center p-5" role="status" aria-live="polite">
      <LoadingNotice className="glass w-full max-w-lg rounded-2xl px-6" />
    </main>
  )
}

// Sign-in is enforced once, by the AuthGuard on the ShellLayout route that wraps these.
function protectedPage(page: ReactNode) {
  return page
}

export default function App() {
  return (
    <div className="flex min-h-[100dvh] flex-col">
      <a href="#main-content" className="skip-link">Skip to content</a>
      <GlobalLoadingIndicator />
      <ScrollToTop />
      <div className="flex-1">
        <AppErrorBoundary>
          <Suspense fallback={<PageLoading />}>
          <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/reset-password" element={<ResetPassword />} />

          <Route element={<AuthGuard><ShellLayout /></AuthGuard>}>

          <Route
            path="/"
            element={
              protectedPage(<Dashboard />)
            }
          />

          <Route
            path="/settings"
            element={
              protectedPage(<Settings />)
            }
          />

          <Route
            path="/admin/users"
            element={
              protectedPage(
                <AdminGuard>
                  <Users />
                </AdminGuard>
              )
            }
          />

          <Route
            path="/admin/email"
            element={
              protectedPage(
                <AdminGuard>
                  <EmailAdministration />
                </AdminGuard>
              )
            }
          />
          <Route
            path="/admin/system"
            element={
              protectedPage(
                <AdminGuard>
                  <SystemMaintenance />
                </AdminGuard>
              )
            }
          />
          <Route
            path="/admin/audit-log"
            element={
              protectedPage(
                <AdminGuard>
                  <AuditLog />
                </AdminGuard>
              )
            }
          />

          <Route
            path="/tools/erp-converter"
            element={
              protectedPage(<AppGuard appKey="erp-to-excel"><ErpConverter /></AppGuard>)
            }
          />
          <Route
            path="/tools/rdc-payables"
            element={
              protectedPage(<AppGuard appKey="rdc-payables"><RdcPayables /></AppGuard>)
            }
          />
          <Route
            path="/tools/unaccounted-transactions"
            element={
              protectedPage(<AppGuard appKey="unaccounted"><UnaccountedTransactions /></AppGuard>)
            }
          />
          <Route
            path="/tools/trial-balance"
            element={
              protectedPage(<AppGuard appKey="trial-balance"><TrialBalance /></AppGuard>)
            }
          />
          <Route
            path="/tools/gstr2b-combinator"
            element={
              protectedPage(<AppGuard appKey="gstr2b-combinator"><Gstr2bCombinator /></AppGuard>)
            }
          />
          <Route
            path="/tools/unapplied-receipts"
            element={
              protectedPage(<AppGuard appKey="unapplied-receipts"><UnappliedReceipts /></AppGuard>)
            }
          />
          <Route
            path="/tools/ultrafine-balance-confirmation"
            element={
              protectedPage(
                <AppGuard appKey="ultrafine-balance-confirmation">
                  <UltrafineBalanceConfirmation />
                </AppGuard>
              )
            }
          />
          <Route
            path="/tools/rdc-balance-reminder"
            element={
              protectedPage(
                <AppGuard appKey="rdc-balance-reminder">
                  <RdcBalanceReminder />
                </AppGuard>
              )
            }
          />
          <Route
            path="/tools/ultrafine-payment-reminder"
            element={
              protectedPage(
                <AppGuard appKey="ultrafine-payment-reminder">
                  <UltrafinePaymentReminder />
                </AppGuard>
              )
            }
          />
          <Route
            path="/tools/ultrafine-fse-reminder"
            element={
              protectedPage(
                <AppGuard appKey="ultrafine-fse-reminder">
                  <UltrafineFseReminder />
                </AppGuard>
              )
            }
          />
          <Route
            path="/tools/ultrafine-cashflow"
            element={
              protectedPage(
                <AppGuard appKey="ultrafine-cashflow">
                  <UltrafineCashflow />
                </AppGuard>
              )
            }
          />
          <Route
            path="/tools/gst-invoice-adder"
            element={
              protectedPage(<AppGuard appKey="gst-invoice-adder"><GstInvoiceAdder /></AppGuard>)
            }
          />
          <Route
            path="/tools/closing-period-report"
            element={
              protectedPage(<AppGuard appKey="closing-period-report"><ClosingPeriodReport /></AppGuard>)
            }
          />
          <Route
            path="/tools/iocl-balance"
            element={
              protectedPage(<AppGuard appKey="iocl-balance-monitor"><IoclBalanceMonitor /></AppGuard>)
            }
          />
          <Route
            path="/tools/invoice-booking-tracker"
            element={
              protectedPage(<AppGuard appKey="invoice-booking-tracker"><InvoiceBookingTracker /></AppGuard>)
            }
          />
          <Route
            path="/tools/creditors-ageing"
            element={
              protectedPage(<AppGuard appKey="creditors-ageing-report"><CreditorsAgeing /></AppGuard>)
            }
          />
          <Route
            path="/tools/trial-balance-formatter"
            element={
              protectedPage(<AppGuard appKey="trial-balance-formatter"><TrialBalanceFormatter /></AppGuard>)
            }
          />
          <Route
            path="/tools/untagged-invoices-report"
            element={
              protectedPage(<AppGuard appKey="untagged-invoices-report"><UntaggedInvoicesReport /></AppGuard>)
            }
          />
          <Route
            path="/tools/debtors-reports-auto-mailer"
            element={
              protectedPage(<AppGuard appKey="debtors-reports-auto-mailer"><DebtorsReportsAutoMailer /></AppGuard>)
            }
          />
          <Route
            path="/tools/creditors-reports-auto-mailer"
            element={
              protectedPage(<AppGuard appKey="creditors-reports-auto-mailer"><CreditorsReportsAutoMailer /></AppGuard>)
            }
          />
          <Route
            path="/tools/rdc-sales-register-report"
            element={
              protectedPage(<AppGuard appKey="rdc-sales-register-report"><RdcSalesRegisterReport /></AppGuard>)
            }
          />
          <Route
            path="/tools/unidentified-entries"
            element={
              protectedPage(<AppGuard appKey="unidentified-entries"><UnidentifiedEntries /></AppGuard>)
            }
          />
          <Route
            path="/tools/lc-stamper"
            element={
              protectedPage(<AppGuard appKey="lc-stamper"><LcStamper /></AppGuard>)
            }
          />
          <Route
            path="/tools/hsbc-tradepay"
            element={
              protectedPage(<AppGuard appKey="hsbc-tradepay"><HsbcTradepay /></AppGuard>)
            }
          />
          <Route
            path="/tools/sales-invoices"
            element={
              protectedPage(<AppGuard appKey="sales-invoices"><SalesInvoices /></AppGuard>)
            }
          />
          <Route
            path="/tools/dms-invoice-downloader"
            element={
              protectedPage(<AppGuard appKey="dms-invoice-downloader"><DmsDownloader /></AppGuard>)
            }
          />
          <Route
            path="/tools/hundi-party-separator"
            element={
              protectedPage(<AppGuard appKey="hundi-party-separator"><HundiSeparator /></AppGuard>)
            }
          />
          <Route
            path="/tools/iocl-reco"
            element={
              protectedPage(<AppGuard appKey="ultrafine-iocl-reco"><IoclReco /></AppGuard>)
            }
          />
          <Route
            path="/tools/bank-reco"
            element={
              protectedPage(<AppGuard appKey="bank-reco"><BankReco /></AppGuard>)
            }
          />

          </Route>

          <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
          </Suspense>
        </AppErrorBoundary>
      </div>
    </div>
  )
}
