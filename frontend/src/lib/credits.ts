/** The collaborator field as a list of names: split at commas, extra spaces removed, and a word typed all in
 *  small letters given a capital. Matches `format_collaborators` in the backend. Jarjish's own name, typed in as
 *  a collaborator, is left out: the line must never read "by Jarjish & Jarjish". */
export function collaboratorNames(raw: string | null | undefined): string[] {
  return (raw ?? '')
    .split(/[,;&]/)
    .map((name) =>
      name
        .split(/\s+/)
        .filter(Boolean)
        .map((word) => (word === word.toLowerCase() ? word.charAt(0).toUpperCase() + word.slice(1) : word))
        .join(' '),
    )
    .filter((name) => name && !/^jarjish\b/i.test(name))
}
