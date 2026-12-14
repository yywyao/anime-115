import { SeaImage } from '@/components/shared/sea-image'
import { useCallback, useEffect, useRef, useState } from 'react'
import type { ComponentProps } from 'react'
import { artworkCandidates, artworkPlaceholder } from './artwork-candidates.js'
export { artworkCandidates, artworkPlaceholder } from './artwork-candidates.js'

const ARTWORK_LOAD_TIMEOUT_MS = 12_000

export function isLandscapeImage({ naturalWidth, naturalHeight }: HTMLImageElement) {
  return naturalHeight > 0 && naturalWidth >= 1.4 * naturalHeight
}

const retryAfter = new Map<string, number>()

export function useArtwork(candidates: unknown[], placeholder = false) {
  const paths = artworkCandidates(candidates)
  if (placeholder) paths.push(artworkPlaceholder)
  const key = JSON.stringify(paths)
  const [failed, setFailed] = useState<string[]>([])
  useEffect(() => setFailed([]), [key])
  const src = paths.find(path => !failed.includes(path) && (retryAfter.get(path) || 0) <= Date.now())
  const fail = useCallback((network = false) => {
    if (!src) return
    if (network) {
      if (retryAfter.size >= 512) retryAfter.delete(retryAfter.keys().next().value!)
      retryAfter.set(src, Date.now() + 90000)
    }
    setFailed(previous => [...previous, src])
  }, [src])
  return { src, fail }
}

type ArtworkImageProps = Omit<ComponentProps<typeof SeaImage>, 'src'> & {
  candidates: unknown[]
  fallback?: boolean
  landscape?: boolean
  portrait?: boolean
}

type ArtworkCandidateProps = Omit<ArtworkImageProps, 'candidates' | 'fallback'> & {
  src: string
  fail: (network?: boolean) => void
}

type ArtworkEventHandler = NonNullable<ComponentProps<typeof SeaImage>['onError']>

export function useArtworkCandidate(src: string | undefined, fail: (network?: boolean) => void, {
  landscape = false,
  portrait = false,
  onError,
  onLoad,
}: {
  landscape?: boolean
  portrait?: boolean
  onError?: ArtworkEventHandler
  onLoad?: ArtworkEventHandler
} = {}) {
  const settled = useRef(false)
  const timeout = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const image = useRef<HTMLImageElement | null>(null)

  const clearTimeout = useCallback(() => {
    if (timeout.current) globalThis.clearTimeout(timeout.current)
    timeout.current = undefined
  }, [])

  useEffect(() => {
    settled.current = false
    clearTimeout()
    if (!src) return
    const startTimeout = () => {
      timeout.current = globalThis.setTimeout(() => {
        timeout.current = undefined
        if (settled.current) return
        settled.current = true
        fail(true)
      }, ARTWORK_LOAD_TIMEOUT_MS)
    }
    const target = image.current
    if (!target || typeof IntersectionObserver === 'undefined') {
      startTimeout()
      return clearTimeout
    }
    if (target.complete && target.naturalWidth > 0) {
      settled.current = true
      return clearTimeout
    }
    const observer = new IntersectionObserver(entries => {
      if (!entries.some(entry => entry.isIntersecting)) return
      observer.disconnect()
      startTimeout()
    }, { rootMargin: '200px' })
    observer.observe(target)
    return () => {
      observer.disconnect()
      clearTimeout()
    }
  }, [clearTimeout, fail, src])

  const subjectCover = Boolean(src && /^https:\/\/lain\.(?:bgm|bangumi)\.tv\/(?:r\/\d+\/)?pic\/cover\//.test(src))

  const handleError = useCallback((event: Parameters<ArtworkEventHandler>[0]) => {
    settled.current = true
    clearTimeout()
    fail(true)
    onError?.(event)
  }, [clearTimeout, fail, onError])

  const handleLoad = useCallback((event: Parameters<ArtworkEventHandler>[0]) => {
    settled.current = true
    clearTimeout()
    const { naturalWidth, naturalHeight } = event.currentTarget
    if (landscape ? !isLandscapeImage(event.currentTarget) : (portrait || subjectCover) && src !== artworkPlaceholder && (!naturalWidth || naturalWidth >= naturalHeight)) fail()
    else onLoad?.(event)
  }, [clearTimeout, fail, landscape, onLoad, portrait, subjectCover, src])

  return { ref: image, onError: handleError, onLoad: handleLoad }
}

function ArtworkCandidate({ src, fail, landscape = false, portrait = false, onError, onLoad, ...props }: ArtworkCandidateProps) {
  const handlers = useArtworkCandidate(src, fail, { landscape, portrait, onError, onLoad })
  return <SeaImage {...props} src={src} {...handlers} />
}

export function ArtworkImage({ candidates, fallback = false, ...props }: ArtworkImageProps) {
  const { src, fail } = useArtwork(candidates, fallback)
  return src ? <ArtworkCandidate key={src} {...props} src={src} fail={fail} /> : null
}
