import { useLoaderMark } from '@/components/LogoLoader'
import { cn } from '@/utils/cn'

/** A postage stamp with the company logo, for the head of a mail preview. */
export function PostageStamp({ className }: { className?: string }) {
  const mark = useLoaderMark()
  return (
    <span aria-hidden="true" className={cn('postage-stamp', className)}>
      <span className="postage-stamp-face">
        {mark ? <img src={mark.image} alt="" /> : <b>RDC</b>}
        <span>Accounts mail</span>
      </span>
    </span>
  )
}

/** The "Email preview" heading with its stamp. */
export function MailPreviewHeading({ label = 'Email preview' }: { label?: string }) {
  return (
    <span className="flex items-end justify-between gap-3">
      <span className="text-sm font-medium text-ink-dim">{label}</span>
      <PostageStamp />
    </span>
  )
}
