import { useRouter } from '@tanstack/react-router'
import type { ComponentPropsWithoutRef, MouseEvent } from 'react'

interface SeaLinkProps extends ComponentPropsWithoutRef<'a'> {
  bypassEntryPreloadBudget?: boolean
  warmEntryOnViewport?: boolean
}

// Anime115 routes use the existing Python paths and browser history.
export function SeaLink({ href, onClick, bypassEntryPreloadBudget, warmEntryOnViewport, ...props }: SeaLinkProps) {
  const router = useRouter()
  function navigate(event: MouseEvent<HTMLAnchorElement>) {
    onClick?.(event)
    if (event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return
    if (!href?.startsWith('/') || href.startsWith('//') || props.target || props.download) return
    event.preventDefault()
    void router.navigate({ to: href })
  }
  return <a href={href} {...props} onClick={navigate} />
}
