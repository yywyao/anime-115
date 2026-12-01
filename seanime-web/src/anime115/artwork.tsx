import { SeaImage } from '@/components/shared/sea-image'
import { useEffect, useState } from 'react'
import type { ComponentProps } from 'react'
import { artworkCandidates, artworkPlaceholder } from './artwork-candidates.js'
export { artworkCandidates, artworkPlaceholder } from './artwork-candidates.js'

export function useArtwork(candidates: unknown[], placeholder = false) {
  const paths = artworkCandidates(candidates)
  if (placeholder) paths.push(artworkPlaceholder)
  const key = JSON.stringify(paths)
  const [failed, setFailed] = useState<string[]>([])
  useEffect(() => setFailed([]), [key])
  const src = paths.find(path => !failed.includes(path))
  return { src, fail: () => src && setFailed(previous => [...previous, src]) }
}

type ArtworkImageProps = Omit<ComponentProps<typeof SeaImage>, 'src'> & {
  candidates: unknown[]
  fallback?: boolean
}

export function ArtworkImage({ candidates, fallback = false, onError, ...props }: ArtworkImageProps) {
  const { src, fail } = useArtwork(candidates, fallback)
  return src ? <SeaImage key={src} {...props} src={src} onError={event => { fail(); onError?.(event) }} /> : null
}
