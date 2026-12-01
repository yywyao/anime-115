// Seanime v3.10.5 media-page-header-components.tsx (GPL-3.0), adapted 2026-11-30.
// Preserves Seanime's full-viewport blurred ambient backdrop while scrolling and localized left text scrim.
import { SeaImage } from '@/components/shared/sea-image'
import { motion, useReducedMotion, useScroll, useTransform } from 'motion/react'
import type { ReactNode } from 'react'

export function MediaPageHeader({ children, backgroundImage, coverImage, onError }: {
  children?: ReactNode; backgroundImage?: string; coverImage?: string; onError?: () => void
}) {
  const reduced = useReducedMotion()
  const { scrollY } = useScroll()
  const bannerOpacity = useTransform(scrollY, [0, 140, 360], [1, 0.45, 0])
  const ambientOpacity = useTransform(scrollY, [40, 220], [0, 1])
  const banner = backgroundImage || coverImage
  return (
    <motion.div
      initial={reduced ? false : { opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={{ duration: 0.18, ease: 'easeOut' }}
      className="__meta-page-header relative group/media-page-header"
      data-media-page-header
    >
      {/* Persistent low-luminance blurred backdrop visible across lower detail sections when scrolling */}
      <motion.div
        data-media-page-header-blurred-background
        style={{ opacity: reduced ? 1 : ambientOpacity }}
        className="pointer-events-none fixed inset-0 z-[2] overflow-hidden select-none bg-[--background]"
      >
        {banner && (
          <SeaImage
            data-media-page-header-blurred-background-image
            src={banner}
            alt=""
            fill
            sizes="100vw"
            className="object-cover object-center opacity-[0.14] blur-2xl scale-105"
          />
        )}
        <div
          data-media-page-header-blurred-background-blur
          className="absolute inset-0"
          style={{
            background:
              'linear-gradient(to bottom, color-mix(in srgb, var(--background) 18%, transparent) 0%, color-mix(in srgb, var(--background) 52%, transparent) 45%, color-mix(in srgb, var(--background) 82%, transparent) 100%)',
          }}
        />
      </motion.div>

      {children}

      <motion.div
        data-media-page-header-banner
        style={{ opacity: bannerOpacity }}
        className="fixed top-0 left-0 lg:left-[-5rem] z-[3] h-[22rem] lg:h-[32rem] w-full lg:w-[calc(100%_+_5rem)] scroll-locked-offset bg-[--background] pointer-events-none"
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
              onError={onError}
              onLoad={event => {
                if (event.currentTarget.naturalWidth <= event.currentTarget.naturalHeight) onError?.()
              }}
            />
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
          <div
            data-media-page-header-banner-bottom-gradient
            className="absolute bottom-0 z-[3] h-[45%] dark:h-[68%] w-full"
            style={{
              background:
                'linear-gradient(to bottom, transparent 0%, color-mix(in srgb, var(--background) 18%, transparent) 28%, color-mix(in srgb, var(--background) 56%, transparent) 62%, color-mix(in srgb, var(--background) 88%, transparent) 86%, var(--background) 100%)',
            }}
          />
        </>}
        <div
          className="absolute inset-0 z-[2] block lg:hidden"
          style={{
            background:
              'linear-gradient(to bottom, rgba(7,7,7,0.48) 0%, rgba(7,7,7,0.68) 60%, var(--background) 100%)',
          }}
        />
      </motion.div>
    </motion.div>
  )
}

export function MediaPageHeaderDetailsContainer({ children }: { children?: ReactNode }) {
  return <div className="relative z-[4]"><div data-media-page-header-details-container className="relative z-[4]"><div data-media-page-header-details-inner-container className="relative space-y-8 p-6 sm:p-8 lg:pt-16 lg:pb-5"><motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.18 }} className="space-y-4" data-media-page-header-details-motion-container>{children}</motion.div></div></div></div>
}
