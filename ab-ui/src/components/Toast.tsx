export interface ToastItem {
  id: number
  text: string
  kind: 'ok' | 'err' | 'info'
}

export function ToastHost({ items }: { items: ToastItem[] }) {
  return (
    <div
      className="pointer-events-none fixed bottom-[calc(6rem+env(safe-area-inset-bottom))] right-[4vw] z-toast flex w-[min(92vw,400px)] flex-col gap-2 md:bottom-5 md:right-5"
      role="status"
      aria-live="polite"
      aria-atomic="false"
    >
      {items.map((t) => (
        <div
          key={t.id}
          className={`pointer-events-auto animate-slide-up rounded-xl border px-4 py-3 text-sm shadow-card backdrop-blur-xl ${
            t.kind === 'ok'
              ? 'border-emerald-400/25 bg-emerald-500/15 text-emerald-200'
              : t.kind === 'err'
                ? 'border-red-400/25 bg-red-500/15 text-red-200'
                : 'border-line-2 bg-[#141414]/95 text-fg-2'
          }`}
        >
          {t.text}
        </div>
      ))}
    </div>
  )
}
