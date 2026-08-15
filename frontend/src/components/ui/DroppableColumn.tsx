import React from 'react'
import { useDroppable } from '@dnd-kit/core'
import KanbanColumn from './KanbanColumn'

interface DroppableColumnProps {
  name: string
  count: number
  hasGate: boolean
  isValidTarget: boolean
  children: React.ReactNode
}

export default function DroppableColumn({ name, isValidTarget, ...colProps }: DroppableColumnProps) {
  const { setNodeRef, isOver } = useDroppable({ id: name, disabled: !isValidTarget })

  return (
    <div
      ref={setNodeRef}
      className={isOver && isValidTarget ? 'ring-2 ring-artsy-pink ring-inset rounded-lg' : undefined}
    >
      <KanbanColumn {...colProps} name={name} />
    </div>
  )
}
