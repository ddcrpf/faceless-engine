import React from 'react'

interface KanbanColumnProps {
  name: string
  count: number
  hasGate: boolean
  children: React.ReactNode
}

export default function KanbanColumn({ name, count, hasGate, children }: KanbanColumnProps) {
  return (
    <div className="flex-shrink-0 w-48 md:w-56">
      <div className="flex items-center">
        {hasGate && (
          <span className="w-1.5 h-1.5 rounded-full bg-artsy-pink inline-block mr-1" />
        )}
        <span className="text-xs font-semibold uppercase tracking-wide text-on-surface-variant">
          {name}
        </span>
        <span className="text-xs bg-surface-container px-1.5 py-0.5 rounded text-on-surface-variant ml-auto">
          {count}
        </span>
      </div>
      <div className="mt-2 space-y-1.5 min-h-16">
        {children}
      </div>
    </div>
  )
}
