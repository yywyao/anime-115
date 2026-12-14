// Seanime v3.10.5 media-page-header-components.tsx (GPL-3.0), adapted 2026-11-30.
// Keep the illustration stationary and blend its full stack into the page surface.
import { SeaImage } from '@/components/shared/sea-image'
import { motion, useReducedMotion } from 'motion/react'
import { useCallback, useLayoutEffect, useRef, type ReactNode } from 'react'
import { useArtworkCandidate } from '../artwork'

export function MediaPageHeader({ children, backgroundImage, coverImage, onError }: {
  children?: ReactNode; backgroundImage?: string; coverImage?: string; onError?: (network?: boolean) => void
}) {
  const reduced = useReducedMotion()
  const banner = backgroundImage || coverImage
  const fail = useCallback((network?: boolean) => onError?.(network), [onError])
  const handlers = useArtworkCandidate(banner, fail, { landscape: true })
  const header = useRef<HTMLDivElement>(null)
  const layer = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const node = header.current
    const image = layer.current
    if (!node || !image) return
    // Follow the actual cover, text and controls, including wrapped phone layouts.
    // The fixed image never responds to scroll progress.
    const measure = () => {
      const controls = node.nextElementSibling?.firstElementChild
      const distance = (controls || node).getBoundingClientRect().bottom - node.getBoundingClientRect().top
      const inset = Math.max(0, node.getBoundingClientRect().top + window.scrollY)
      image.style.height = Math.ceil(distance + inset + 24) + 'px'
    }
    const observer = new ResizeObserver(measure)
    observer.observe(node)
    if (node.nextElementSibling?.firstElementChild) observer.observe(node.nextElementSibling.firstElementChild)
    measure()
    window.addEventListener('resize',measure)
    return () => { observer.disconnect(); window.removeEventListener('resize',measure) }
  }, [])
  return (
    <motion.div
      initial={reduced ? false : { opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={{ duration: reduced ? 0 : 0.18, ease: 'easeOut' }}
      className="__meta-page-header relative group/media-page-header"
      ref={header}
      data-media-page-header
    >
      {children}
      <div
        ref={layer}
        data-media-page-header-banner
        className="fixed inset-x-0 top-0 z-[3] pointer-events-none select-none scroll-locked-offset"
        style={{
          maskImage: 'linear-gradient(to bottom, #000 0%, rgb(0 0 0 / .985) 10%, rgb(0 0 0 / .93) 22%, rgb(0 0 0 / .81) 35%, rgb(0 0 0 / .63) 48%, rgb(0 0 0 / .42) 61%, rgb(0 0 0 / .23) 73%, rgb(0 0 0 / .095) 84%, rgb(0 0 0 / .022) 94%, transparent 100%)',
        }}
      >
        {banner && <>
          <div data-media-page-header-banner-top-gradient className="absolute top-0 z-[2] h-28 w-full bg-gradient-to-b from-[--background] to-transparent opacity-35" />
          <motion.div
            data-media-page-header-banner-image-container
            className="absolute inset-0 h-full w-full overflow-hidden"
            initial={false}
            animate={{ scale: 1 }}
            transition={{ duration: 0.2, ease: 'easeOut' }}
          >
            <SeaImage
              data-media-page-header-banner-image
              src={banner}
              alt=""
              fill
              priority
              sizes="100vw"
              className="z-[1] object-cover object-center"
              {...handlers}
            />
            <div className="absolute inset-0 z-[2] bg-black/10" />
            {/* Left sidebar readability protection */}
            <div
              className="hidden lg:block absolute left-0 z-[2] h-full w-[7rem]"
              style={{ background: 'linear-gradient(to right, rgba(7,7,7,0.92) 0%, rgba(7,7,7,0.72) 55%, rgba(7,7,7,0) 100%)' }}
            />
            {/* Localized left-to-center scrim keeping right artwork vivid while securing AA contrast under text */}
            <div
              data-media-page-header-banner-left-gradient
              className="hidden lg:block absolute left-0 z-[2] h-full w-full max-w-[86rem]"
              style={{
                background:
                  'linear-gradient(to right, rgba(7,7,7,0.94) 0%, rgba(7,7,7,0.78) 70%, rgba(7,7,7,0.6) 88%, rgba(7,7,7,0) 100%)',
              }}
            />
          </motion.div>
          <div className="absolute inset-0 z-[2] lg:hidden"
            style={{ background: 'linear-gradient(to bottom, transparent 16%, rgb(0 0 0 / .16) 33%, rgb(0 0 0 / .68) 55%, rgb(0 0 0 / .72) 80%)' }}
          />
        </>}
      </div>
    </motion.div>
  )
}

export function MediaPageHeaderDetailsContainer({ children }: { children?: ReactNode }) {
  const reduced = useReducedMotion()
  return <div className="relative z-[4]"><div data-media-page-header-details-container className="relative z-[4]"><div data-media-page-header-details-inner-container className="relative space-y-8 p-6 sm:p-8 lg:pt-16 lg:pb-5"><motion.div initial={reduced ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: reduced ? 0 : 0.18 }} className="space-y-4" data-media-page-header-details-motion-container>{children}</motion.div></div></div></div>
}
