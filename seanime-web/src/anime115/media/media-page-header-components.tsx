// Seanime v3.10.5 media-page-header-components.tsx (GPL-3.0), adapted 2026-11-30.
// The banner stays in one scrollable page region and uses only a confirmed backdrop.
import { SeaImage } from '@/components/shared/sea-image'
import { motion, useReducedMotion } from 'motion/react'
import type { ReactNode } from 'react'

export function MediaPageHeader({ children, backgroundImage, onError }: {
  children: ReactNode; backgroundImage?: string; onError?: () => void
}) {
  const reduced = useReducedMotion()
  return (
    <motion.div
      initial={reduced ? false : { opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={{ duration: 0.18, ease: 'easeOut' }}
      className="__meta-page-header relative group/media-page-header isolate overflow-hidden min-h-[20rem] lg:min-h-[30rem]"
      data-media-page-header
    >
      <div data-media-page-header-banner className="absolute inset-0 w-full scroll-locked-offset flex-none object-cover object-center bg-[--background]">
        {backgroundImage && <>
          <div data-media-page-header-banner-top-gradient
            className="w-full absolute z-[2] top-0 h-[8rem] opacity-40 bg-gradient-to-b from-[--background] to-transparent" />
          <motion.div data-media-page-header-banner-image-container
            className="absolute top-0 left-0 scroll-locked-offset w-full h-full overflow-hidden"
            initial={false} animate={{ scale: 1 }} transition={{ duration: 0.2, ease: 'easeOut' }}>
            <SeaImage data-media-page-header-banner-image src={backgroundImage} alt="" fill priority sizes="100vw"
              className="object-cover object-center scroll-locked-offset z-[1]"
              onError={onError}
              onLoad={event => {
                if (event.currentTarget.naturalWidth <= event.currentTarget.naturalHeight) onError?.()
              }}
            />
            <div data-media-page-header-banner-left-gradient
              className="hidden lg:block max-w-[60rem] lg:max-w-[100rem] xl:max-w-[90%] lg:group-hover/media-page-header:max-w-[110rem] xl:group-hover/media-page-header:max-w-[95%] w-full z-[2] h-full absolute left-0 bg-gradient-to-r from-[--background] transition-all to-transparent opacity-95 lg:group-hover/media-page-header:opacity-100 duration-500 ease-out" />
          </motion.div>
          <div data-media-page-header-banner-bottom-gradient
            className="w-full z-[3] absolute bottom-0 h-[70%] bg-gradient-to-t from-[--background] from-0% via-[--background]/80 via-30% to-transparent to-100%" />
        </>}
      </div>
      <div className="relative z-[4] min-h-[20rem] lg:min-h-[30rem] flex flex-col justify-end p-4 lg:p-8">{children}</div>
    </motion.div>
  )
}
