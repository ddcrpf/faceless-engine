import { useDraggable } from '@dnd-kit/core'
import { CSS } from '@dnd-kit/utilities'
import KanbanCard from './KanbanCard'

interface DraggableCardProps {
  id: string
  title: string
  channelName: string
  state: string
  formKey: string
  platformAccounts: Record<string, string> | null
  updatedAt: string
  channelColor: string
  isDraggable: boolean
  onClick?: () => void
}

export default function DraggableCard({ isDraggable, ...cardProps }: DraggableCardProps) {
  const { attributes, listeners, setNodeRef, transform, isDragging } = useDraggable({
    id: cardProps.id,
    data: { videoId: cardProps.id, state: cardProps.state },
    disabled: !isDraggable,
  })

  if (!isDraggable) {
    return <KanbanCard {...cardProps} />
  }

  const style = transform
    ? { transform: CSS.Translate.toString(transform), opacity: isDragging ? 0.4 : 1 }
    : undefined

  return (
    <div ref={setNodeRef} style={style} {...listeners} {...attributes}>
      <KanbanCard {...cardProps} />
    </div>
  )
}
