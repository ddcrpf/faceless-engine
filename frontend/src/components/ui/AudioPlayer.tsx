interface AudioPlayerProps {
  src: string | null
  title?: string
}

export default function AudioPlayer({ src, title }: AudioPlayerProps) {
  if (!src) {
    return (
      <div className="flex items-center justify-center h-16 bg-surface-container-low rounded border border-outline-variant text-sm text-on-surface-variant">
        No audio available
      </div>
    )
  }

  return (
    <div className="bg-surface-container-low rounded border border-outline-variant p-3">
      {title && <p className="text-xs text-on-surface-variant mb-2">{title}</p>}
      <audio controls src={src} className="w-full" />
    </div>
  )
}
