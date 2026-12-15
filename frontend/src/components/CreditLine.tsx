import { collaboratorNames } from '@/lib/credits'

/** The pink heart, drawn here rather than typed as the emoji: Windows PCs with older emoji fonts show the
 *  pink-heart character as an empty box. */
function PinkHeart() {
  return (
    <svg viewBox="0 0 24 24" role="img" aria-label="love" className="mx-[0.3em] inline-block h-[1.15em] w-[1.15em] align-[-0.22em]">
      <path
        fill="#f96fb0"
        d="M12 21.2C11.6 21.2 11.2 21.1 10.9 20.8C5.4 16.3 2 13 2 8.8C2 5.6 4.4 3.2 7.4 3.2C9.2 3.2 10.9 4.1 12 5.6C13.1 4.1 14.8 3.2 16.6 3.2C19.6 3.2 22 5.6 22 8.8C22 13 18.6 16.3 13.1 20.8C12.8 21.1 12.4 21.2 12 21.2Z"
      />
    </svg>
  )
}

/** Alone: "Made with (heart) by Jarjish". With collaborators the heart goes: "Made by Jarjish & First Last, First Last".
 *  A first name and last name are kept on one line together. */
export function CreditLine({ collaborator, signed }: { collaborator?: string | null; signed?: boolean }) {
  const names = collaboratorNames(collaborator)
  return (
    <span className={signed ? 'signed' : undefined}>
      {names.length === 0 ? (
        <>
          Made with
          <PinkHeart />
          by Jarjish
        </>
      ) : (
        'Made by Jarjish'
      )}
      {names.map((name, index) => (
        <span key={`${name}-${index}`}>
          {index === 0 ? ' & ' : ', '}
          <span className="inline-block">{name}</span>
        </span>
      ))}
      {signed && (
        <svg className="sign-stroke" viewBox="0 0 200 12" preserveAspectRatio="none" aria-hidden="true">
          <path pathLength={1} d="M2 8C30 3 62 10 96 6.5S150 2 168 6c8 2 4 6-3 4-9-3 6-8 33-7" />
        </svg>
      )}
    </span>
  )
}
