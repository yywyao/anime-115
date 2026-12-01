// Seanime v3.10.5 media-page-header-components.tsx (GPL-3.0), adapted 2026-11-30.
// The banner stays in one scrollable page region and uses only a confirmed backdrop.
import { SeaImage } from '@/components/shared/sea-image'
import { motion, useReducedMotion, useScroll, useTransform } from 'motion/react'
import type { ReactNode } from 'react'

export function MediaPageHeader({ children, backgroundImage, coverImage, onError }: {
  children?: ReactNode; backgroundImage?: string; coverImage?: string; onError?: () => void
}) {
  const reduced = useReducedMotion()
  const { scrollY } = useScroll()
  const bannerOpacity=useTransform(scrollY,[0,180,480],[1,0.35,0])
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
      {children}
      <motion.div data-media-page-header-banner style={{opacity:bannerOpacity}} className="fixed top-0 left-0 z-[3] h-[20rem] lg:h-[30rem] 2xl:h-[30rem] w-full scroll-locked-offset bg-[--background] pointer-events-none">
        {banner && <>
          <div data-media-page-header-banner-top-gradient className="absolute top-0 z-[2] h-32 w-full bg-gradient-to-b from-[--background] to-transparent opacity-40" />
          <motion.div data-media-page-header-banner-image-container
            className="absolute inset-0 h-full w-full overflow-hidden"
            initial={false} animate={{ scale: 1 }} transition={{ duration: 0.2, ease: 'easeOut' }}>
            <SeaImage data-media-page-header-banner-image src={banner} alt="" fill priority sizes="100vw"
              className="z-[1] object-cover object-center"
              onError={onError}
              onLoad={event => {
                if (event.currentTarget.naturalWidth <= event.currentTarget.naturalHeight) onError?.()
              }}
            />
            <div data-media-page-header-banner-left-gradient className="absolute left-0 z-[2] hidden h-full w-full max-w-[60rem] bg-gradient-to-r from-[--background] to-transparent opacity-95 transition-all duration-500 ease-out lg:block lg:max-w-[100rem] xl:max-w-[90%] lg:group-hover/media-page-header:max-w-[110rem] xl:group-hover/media-page-header:max-w-[95%]" />
            <div data-media-page-header-banner-right-gradient className="absolute left-0 z-[2] hidden h-full w-full max-w-[60rem] bg-gradient-to-r from-[--background] from-25% to-transparent opacity-50 transition-all duration-500 ease-out lg:block xl:max-w-[80rem] lg:group-hover/media-page-header:max-w-[70rem] xl:group-hover/media-page-header:max-w-[90rem]" />
          </motion.div>
          <div data-media-page-header-banner-bottom-gradient className="absolute bottom-0 z-[3] h-[70%] w-full bg-gradient-to-t from-[--background] from-0% via-[--background]/80 via-30% to-transparent to-100%" />
        </>}
        <div className="absolute inset-0 z-[2] block bg-[--background]/70 lg:hidden" />
      </motion.div>
    </motion.div>
  )
}

export function MediaPageHeaderDetailsContainer({ children }: { children?: ReactNode }) {
  return <div className="relative z-[4]"><div data-media-page-header-details-container className="relative z-[4]"><div data-media-page-header-details-inner-container className="relative space-y-8 p-6 sm:p-8 lg:pt-16 lg:pb-5"><motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.18 }} className="space-y-4" data-media-page-header-details-motion-container>{children}</motion.div></div></div></div>
}
