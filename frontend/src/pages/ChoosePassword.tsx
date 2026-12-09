import { useState, type FormEvent } from 'react'
import { ShieldCheck } from 'lucide-react'
import { LogoMark } from '@/components/Logo'
import { Button } from '@/components/Button'
import { Footer } from '@/components/Footer'
import { ThemeToggle } from '@/components/ThemeToggle'
import { PasswordInput } from '@/components/PasswordInput'
import { PasswordStrengthMeter } from '@/components/PasswordStrengthMeter'
import { ApiError, put } from '@/lib/api'
import { useAuth } from '@/lib/auth-context'
import { generateStrongPassword, scorePasswordStrength } from '@/lib/passwordStrength'

// Shown instead of the whole app while the password was chosen by an administrator (a new account,
// or one whose password an admin reset). Nothing else opens until the person has chosen their own.
export default function ChoosePassword() {
  const { user, refresh, logout } = useAuth()
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)

  async function handleSubmit(e: FormEvent) {
    e.preventDefault()
    setError(null)
    if (newPassword !== confirmPassword) {
      setError('The new passwords don’t match.')
      return
    }
    if (!scorePasswordStrength(newPassword).isAcceptable) {
      setError('Choose a stronger password. Use at least 10 characters with uppercase, lowercase, a number, and a symbol.')
      return
    }
    setLoading(true)
    try {
      await put('/settings/password', { current_password: currentPassword, new_password: newPassword })
      await refresh()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not change the password.')
    } finally {
      setLoading(false)
    }
  }

  return (
    <>
      <main id="main-content" className="auth-page relative flex min-h-[calc(100dvh-3.25rem)] flex-col items-center justify-center overflow-hidden px-4 py-16 sm:p-6">
        <div className="absolute top-[max(1rem,env(safe-area-inset-top))] right-[max(1rem,env(safe-area-inset-right))] sm:top-6 sm:right-6">
          <ThemeToggle />
        </div>

        <div className="auth-card max-w-md">
          <div className="mb-6 flex flex-col items-center gap-3 text-center">
            <LogoMark className="h-12 w-12" />
            <div>
              <h1 className="font-display text-3xl font-semibold tracking-[-0.04em] text-ink">Choose your password</h1>
              <p className="mt-2 text-sm text-ink-dim">
                {user?.email ? `${user.email} is signed in with a temporary password. ` : ''}
                Choose a password of your own to continue.
              </p>
            </div>
          </div>

          <form className="flex flex-col gap-4" onSubmit={handleSubmit}>
            <label className="flex flex-col gap-1.5 text-sm">
              <span className="font-medium text-ink-dim">Temporary password</span>
              <PasswordInput
                autoFocus
                required
                autoComplete="current-password"
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                placeholder="The one you just signed in with"
              />
            </label>

            <label className="flex flex-col gap-1.5 text-sm">
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium text-ink-dim">New password</span>
                <button
                  type="button"
                  onClick={() => {
                    const generated = generateStrongPassword()
                    setNewPassword(generated)
                    setConfirmPassword(generated)
                  }}
                  className="text-xs font-medium text-accent hover:underline"
                >
                  Generate strong password
                </button>
              </div>
              <PasswordInput
                required
                minLength={10}
                autoComplete="new-password"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                placeholder="At least 10 characters"
              />
              <PasswordStrengthMeter password={newPassword} />
            </label>

            <label className="flex flex-col gap-1.5 text-sm">
              <span className="font-medium text-ink-dim">Confirm new password</span>
              <PasswordInput
                required
                minLength={10}
                autoComplete="new-password"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                placeholder="Repeat your new password"
              />
            </label>

            {error && (
              <p role="alert" className="rounded-xl border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-500">
                {error}
              </p>
            )}

            <Button
              type="submit"
              variant="primary"
              loading={loading}
              disabled={!currentPassword || !scorePasswordStrength(newPassword).isAcceptable || !confirmPassword}
              className="mt-2 w-full"
            >
              Save and continue
            </Button>

            <button
              type="button"
              onClick={() => void logout()}
              className="text-center text-sm text-ink-dim underline-offset-2 hover:text-accent hover:underline"
            >
              Sign out
            </button>
          </form>
          <p className="mt-7 flex items-center justify-center gap-2 border-t border-border pt-5 text-xs text-ink-faint">
            <ShieldCheck className="h-4 w-4 text-accent" strokeWidth={1.8} />
            Your password is known only to you
          </p>
        </div>
      </main>
      <Footer />
    </>
  )
}
