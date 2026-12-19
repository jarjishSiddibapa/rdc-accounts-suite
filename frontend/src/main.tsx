import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { MotionConfig } from 'motion/react'
import './index.css'
import './christmas.css'
import { ChristmasProvider } from './lib/christmas'
import App from './App.tsx'
import { AuthProvider } from './lib/auth-context.tsx'
import { installScrollFade } from './lib/scroll-fade.ts'

installScrollFade()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <MotionConfig reducedMotion="user">
      <BrowserRouter>
        <AuthProvider>
          <ChristmasProvider>
            <App />
          </ChristmasProvider>
        </AuthProvider>
      </BrowserRouter>
    </MotionConfig>
  </StrictMode>,
)
