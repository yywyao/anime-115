export function Skeleton({ className = '' }: { className?: string }) {
  return <div aria-hidden className={`shimmer rounded-lg bg-surface-1 ${className}`} />
}

export function CardSkeleton() {
  return (
    <div className="w-full" aria-hidden>
      <Skeleton className="aspect-[6/8] w-full rounded-[10px]" />
      <Skeleton className="mt-2 h-3.5 w-4/5" />
      <Skeleton className="mt-1.5 h-3 w-2/5" />
    </div>
  )
}

export function RowSkeleton({ count = 6 }: { count?: number }) {
  return (
    <div className="flex gap-4 overflow-hidden">
      {Array.from({ length: count }).map((_, i) => (
        <div key={i} className="w-[132px] shrink-0 sm:w-[148px] lg:w-[160px]">
          <CardSkeleton />
        </div>
      ))}
    </div>
  )
}