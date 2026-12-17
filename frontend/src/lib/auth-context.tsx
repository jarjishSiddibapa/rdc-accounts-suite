import {
  createContext,
  lazy,
  Suspense,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { ApiError, AUTH_EXPIRED_EVENT, get, post } from './api'
import { setTechnicalErrorVisibility } from './error-visibility'
import {
  announceLogout,
  clearIdleSessionState,
  prepareTabSession,
  startIdleSession,
  subscribeToTabLogout,
} from './tab-session'

// Lazy: pulls in Modal + Motion, which every page (including the
// unauthenticated login screen) would otherwise have to load upfront just
// for a warning that only ever shows after 29 idle minutes.
const IdleWarningModal = lazy(() =>
  import('@/components/IdleWarningModal').then((m) => ({ default: m.IdleWarningModal })),
)

export type Role = 'admin' | 'user'

export interface AuthUser {
  email: string
  first_name: string | null
  last_name: string | null
  role: Role
  // Regular users receive only explicit grants (an empty list means no app
  // access). Null is reserved for admins, who always have full access.
  allowed_apps: string[] | null
  // Applications an administrator switched off: hidden from everyone, admins included.
  inactive_apps?: string[]
  // True while an administrator chose the password: the person must pick their own before the app opens.
  must_change_password?: boolean
}

interface AuthContextValue {
  user: AuthUser | null
  loading: boolean
  login: (email: string, password: string) => Promise<void>
  logout: () => Promise<void>
  refresh: () => Promise<void>
  recheck: () => Promise<void>
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null)
  const [loading, setLoading] = useState(true)
  const [showIdleWarning, setShowIdleWarning] = useState(false)
  // The check made as the app opens. Sign-in waits for it: a late "not signed in" (or the clean-up
  // sign-out of a fresh tab) would otherwise undo a sign-in made while it was still running.
  const openingCheck = useRef<Promise<void>>(Promise.resolve())

  const refresh = useCallback(async () => {
    try {
      const me = await get<AuthUser>('/auth/me')
      setTechnicalErrorVisibility(me.role === 'admin')
      setUser(me)
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setTechnicalErrorVisibility(false)
        setUser(null)
      } else {
        setTechnicalErrorVisibility(false)
        setUser(null)
      }
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    openingCheck.current = (async () => {
      setLoading(true)
      try {
        const requireFreshLogin = await prepareTabSession()
        if (requireFreshLogin) {
          try {
            await post('/auth/logout')
          } catch {
            // The client still requires credentials even if the cleanup request cannot reach the server.
          }
          clearIdleSessionState()
          if (!cancelled) {
            setTechnicalErrorVisibility(false)
            setUser(null)
          }
          return
        }
        const me = await get<AuthUser>('/auth/me')
        if (!cancelled) {
          setTechnicalErrorVisibility(me.role === 'admin')
          setUser(me)
        }
      } catch {
        if (!cancelled) {
          setTechnicalErrorVisibility(false)
          setUser(null)
        }
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    const handleExpired = () => {
      clearIdleSessionState()
      setTechnicalErrorVisibility(false)
      setUser(null)
      setShowIdleWarning(false)
      announceLogout()
    }
    window.addEventListener(AUTH_EXPIRED_EVENT, handleExpired)
    return () => window.removeEventListener(AUTH_EXPIRED_EVENT, handleExpired)
  }, [])

  useEffect(
    () =>
      subscribeToTabLogout(() => {
        clearIdleSessionState()
        setTechnicalErrorVisibility(false)
        setUser(null)
        setShowIdleWarning(false)
      }),
    [],
  )

  useEffect(() => {
    if (!user) return
    return startIdleSession(
      () => {
        clearIdleSessionState()
        setTechnicalErrorVisibility(false)
        setUser(null)
        setShowIdleWarning(false)
        announceLogout()
        void post('/auth/logout').catch(() => {
          // The local session is already closed; server-side idle validation
          // remains the fallback if the network is temporarily unavailable.
        })
      },
      () => post('/auth/activity'),
      () => setShowIdleWarning(true),
      () => setShowIdleWarning(false),
    )
  }, [user])

  // Picks up what an administrator changed meanwhile (an application switched off, access given) without
  // disturbing the page: nothing happens when nothing changed or the check fails.
  const recheck = useCallback(async () => {
    try {
      const me = await get<AuthUser>('/auth/me')
      setUser((current) => (current && JSON.stringify(current) !== JSON.stringify(me) ? me : current))
    } catch {
      // The next request of the page itself reports a real problem.
    }
  }, [])

  const login = useCallback(async (email: string, password: string) => {
    await openingCheck.current
    const me = await post<AuthUser>('/auth/login', { email, password })
    setTechnicalErrorVisibility(me.role === 'admin')
    setUser(me)
  }, [])

  const logout = useCallback(async () => {
    try {
      await post('/auth/logout')
    } finally {
      clearIdleSessionState()
      setTechnicalErrorVisibility(false)
      setUser(null)
      setShowIdleWarning(false)
      announceLogout()
    }
  }, [])

  const value = useMemo(
    () => ({ user, loading, login, logout, refresh, recheck }),
    [user, loading, login, logout, refresh, recheck],
  )

  return (
    <AuthContext.Provider value={value}>
      {children}
      {showIdleWarning && (
        <Suspense fallback={null}>
          <IdleWarningModal open onStayLoggedIn={() => setShowIdleWarning(false)} />
        </Suspense>
      )}
    </AuthContext.Provider>
  )
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) {
    throw new Error('useAuth must be used within an AuthProvider')
  }
  return ctx
}
