import { useState, useEffect } from 'react'

interface ScriptEditorProps {
  initialBody: string
  onBodyChange: (body: string, isDirty: boolean) => void
}

export default function ScriptEditor({ initialBody, onBodyChange }: ScriptEditorProps) {
  const [body, setBody] = useState(initialBody)

  useEffect(() => {
    setBody(initialBody)
  }, [initialBody])

  function handleChange(e: React.ChangeEvent<HTMLTextAreaElement>) {
    const next = e.target.value
    setBody(next)
    onBodyChange(next, next !== initialBody)
  }

  const isDirty = body !== initialBody

  return (
    <div className="flex flex-col gap-1 h-full">
      <textarea
        value={body}
        onChange={handleChange}
        className="flex-1 w-full min-h-[400px] resize-none rounded border border-outline-variant bg-surface-container-low p-3 text-sm leading-relaxed text-ink/90 focus:outline-none focus:ring-1 focus:ring-primary"
        spellCheck={false}
      />
      {isDirty && (
        <p className="text-xs text-amber-600">
          Edited — changes will be submitted
        </p>
      )}
    </div>
  )
}
