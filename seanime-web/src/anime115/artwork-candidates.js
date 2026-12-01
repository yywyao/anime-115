export const artworkPlaceholder = '/artwork-placeholder.svg'

// Keep server order, remove invalid/duplicate entries and leave the placeholder
// until the end even when a legacy projection includes it early.
export function artworkCandidates(...values) {
  const result = []
  for (const value of values.flat(Infinity)) {
    if (typeof value !== 'string' || !/^(https:\/\/|\/(?!\/))/.test(value) || value === artworkPlaceholder) continue
    if (!result.includes(value)) result.push(value)
  }
  return result
}
