import { lazy, Suspense, useEffect, type ReactNode } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { AuthGuard, AdminGuard, AppGuard } from '@/components/AuthGuard'
import { AppErrorBoundary } from '@/components/AppErrorBoundary'
import { GlobalLoadingIndicator, LoadingNotice } from '@/components/LoadingNotice'

const ShellLayout = lazy(() => import('@/components/ShellLayout').then((m) => ({ default: m.ShellLayout })))
const Login = lazy(() => import('@/pages/Login'))
const ResetPassword = lazy(() => import('@/pages/ResetPassword'))
const Dashboard = lazy(() => import('@/pages/Dashboard'))
const Settings = lazy(() => import('@/pages/Settings'))
const Users = lazy(() => import('@/pages/admin/Users'))
const EmailAdministration = lazy(() => import('@/pages/admin/EmailAdministration'))
const SystemMaintenance = lazy(() => import('@/pages/admin/SystemMaintenance'))
const AuditLog = lazy(() => import('@/pages/admin/AuditLog'))
const ErpConverter = lazy(() => import('@/pages/tools/ErpConverter'))
const RdcPayables = lazy(() => import('@/pages/tools/RdcPayables'))
const UnaccountedTransactions = lazy(() => import('@/pages/tools/UnaccountedTransactions'))
const TrialBalance = lazy(() => import('@/pages/tools/TrialBalance'))
const Gstr2bCombinator = lazy(() => import('@/pages/tools/Gstr2bCombinator'))
const UnappliedReceipts = lazy(() => import('@/pages/tools/UnappliedReceipts'))
const UltrafineBalanceConfirmation = lazy(() => import('@/pages/tools/UltrafineBalanceConfirmation'))
const UltrafinePaymentReminder = lazy(() => import('@/pages/tools/UltrafinePaymentReminder'))
const UltrafineFseReminder = lazy(() => import('@/pages/tools/UltrafineFseReminder'))
const UltrafineCashflow = lazy(() => import('@/pages/tools/UltrafineCashflow'))
const GstInvoiceAdder = lazy(() => import('@/pages/tools/GstInvoiceAdder'))
const ClosingPeriodReport = lazy(() => import('@/pages/tools/ClosingPeriodReport'))
const IoclBalanceMonitor = lazy(() => import('@/pages/tools/IoclBalanceMonitor'))
const InvoiceBookingTracker = lazy(() => import('@/pages/tools/InvoiceBookingTracker'))
const CreditorsAgeing = lazy(() => import('@/pages/tools/CreditorsAgeing'))
const TrialBalanceFormatter = lazy(() => import('@/pages/tools/TrialBalanceFormatter'))
const UntaggedInvoicesReport = lazy(() => import('@/pages/tools/UntaggedInvoicesReport'))
const DebtorsReportsAutoMailer = lazy(() => import('@/pages/tools/DebtorsReportsAutoMailer'))
const RdcSalesRegisterReport = lazy(() => import('@/pages/tools/RdcSalesRegisterReport'))
const UnidentifiedEntries = lazy(() => import('@/pages/tools/UnidentifiedEntries'))
const LcStamper = lazy(() => import('@/pages/tools/LcStamper'))
const HsbcTradepay = lazy(() => import('@/pages/tools/HsbcTradepay'))
const SalesInvoices = lazy(() => import('@/pages/tools/SalesInvoices'))
const DmsDownloader = lazy(() => import('@/pages/tools/DmsDownloader'))
const HundiSeparator = lazy(() => import('@/pages/tools/HundiSeparator'))
const BankReco = lazy(() => import('@/pages/tools/BankReco'))
const RdcBalanceReminder = lazy(() => import('@/pages/tools/RdcBalanceReminder'))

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
