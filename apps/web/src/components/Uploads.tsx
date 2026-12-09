import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { documentStatus, uploadDocument, type DocumentStatus } from '@/lib/api'
import { cn } from '@/lib/utils'

const ACCEPT = '.md,.markdown,.txt,.html,.htm,.csv,.pdf,.docx,.png,.jpg,.jpeg,.mp3,.wav'

const TONE: Record<DocumentStatus['status'], string> = {
  queued: 'text-muted-foreground',
  processing: 'text-amber',
  indexed: 'text-tick',
  quarantined: 'text-pencil',
  failed: 'text-pencil',
}

type Row = DocumentStatus | { id: string; filename: string; status: 'failed'; error: string; chunks: 0 }

export function Uploads() {
  const [rows, setRows] = useState<Row[]>([])
  const input = useRef<HTMLInputElement>(null)

  // Poll documents still being indexed.
  useEffect(() => {
    const pending = rows.filter((r) => r.status === 'queued' || r.status === 'processing')
    if (!pending.length) return
    const timer = window.setTimeout(async () => {
      const fresh = await Promise.all(pending.map((r) => documentStatus(r.id).catch(() => r)))
      setRows((all) => all.map((r) => fresh.find((f) => f.id === r.id) ?? r))
    }, 800)
    return () => window.clearTimeout(timer)
  }, [rows])

  async function add(files: FileList | null) {
    for (const file of Array.from(files ?? [])) {
      try {
        const created = await uploadDocument(file)
        setRows((all) => [created, ...all])
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error)
        setRows((all) => [
          { id: crypto.randomUUID(), filename: file.name, status: 'failed', error: message, chunks: 0 },
          ...all,
        ])
      }
    }
    if (input.current) input.current.value = ''
  }

  return (
    <section aria-labelledby="docs-title" className="space-y-3">
      <div className="flex items-center justify-between gap-3">
        <h2 id="docs-title" className="text-sm font-semibold">
          Documents
        </h2>
        <input
          ref={input}
          id="upload"
          type="file"
          accept={ACCEPT}
          multiple
          aria-label="Upload documents"
          className="sr-only"
          onChange={(e) => void add(e.target.files)}
        />
        <Button size="sm" variant="outline" onClick={() => input.current?.click()}>
          Add document
        </Button>
      </div>
      <p className="text-sm leading-relaxed text-muted-foreground">
        Added documents are parsed, chunked and indexed next to the corpus; ask about them once they
        show as indexed.
      </p>
      {rows.length > 0 && (
        <ul className="space-y-1.5" aria-label="Uploaded documents" aria-live="polite">
          {rows.map((r) => (
            <li key={r.id} className="rounded-md border border-border bg-paper px-3 py-2 text-xs">
              <div className="flex items-baseline justify-between gap-2">
                <span className="min-w-0 truncate font-mono">{r.filename}</span>
                <span className={cn('shrink-0 font-medium', TONE[r.status])}>
                  {r.status === 'indexed' ? `indexed · ${r.chunks} passages` : r.status}
                </span>
              </div>
              {r.error && <p className="mt-1 text-pencil">{r.error}</p>}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
