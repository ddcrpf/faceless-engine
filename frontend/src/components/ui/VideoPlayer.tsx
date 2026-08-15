interface VideoPlayerProps {
  src: string | null
  title?: string
}

export default function VideoPlayer({ src, title }: VideoPlayerProps) {
  if (!src) {
    return (
      <div className="flex items-center justify-center h-32 bg-surface-container-low rounded border border-outline-variant text-sm text-on-surface-variant">
        No video available
      </div>
    )
  }

  return (
    <div className="bg-surface-container-low rounded border border-outline-variant p-3">
      {title && <p className="text-xs text-on-surface-variant mb-2">{title}</p>}
      <video controls src={src} className="w-full rounded-sm" />
    </div>
  )
}
