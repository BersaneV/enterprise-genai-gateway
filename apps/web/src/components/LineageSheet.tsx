import { useEffect, useState } from 'react'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { answerLineage, type Lineage } from '@/lib/api'

/** Audit view of one answer: which passage of which document version it cited, and with what. */
export function LineageSheet({ answerId, onClose }: { answerId: string | null; onClose: () => void }) {
  // Results are keyed by answer id, so opening another answer never shows the previous lineage.
  const [loaded, setLoaded] = useState<{ id: string; lineage?: Lineage; error?: string } | null>(null)

  useEffect(() => {
    if (!answerId) return
    let live = true
    answerLineage(answerId)
      .then((lineage) => live && setLoaded({ id: answerId, lineage }))
      .catch((e: unknown) => live && setLoaded({ id: answerId, error: e instanceof Error ? e.message : String(e) }))
    return () => {
      live = false
    }
  }, [answerId])

  const current = loaded?.id === answerId ? loaded : null
  const lineage = current?.lineage ?? null
  const error = current?.error ?? null

  return (
    <Dialog open={answerId !== null} onOpenChange={(open) => !open && onClose()}>
      {answerId && (
        <DialogContent className="max-h-[85dvh] gap-4 overflow-y-auto bg-paper sm:max-w-2xl" aria-describedby="lineage-meta">
          <DialogHeader className="gap-1 text-left">
            <DialogTitle>Answer lineage</DialogTitle>
            <DialogDescription id="lineage-meta" className="font-mono text-xs break-all">
              {answerId}
            </DialogDescription>
          </DialogHeader>
          {error && <p role="alert" className="text-sm text-pencil">Could not load the lineage: {error}</p>}
          {!lineage && !error && <p role="status" className="text-sm text-muted-foreground">Loading…</p>}
          {lineage && (
            <>
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
                <dt className="text-muted-foreground">Prompt</dt>
                <dd className="font-mono text-xs">{lineage.prompt || '—'}</dd>
                <dt className="text-muted-foreground">Model</dt>
                <dd className="font-mono text-xs">
                  {lineage.model}
                  {lineage.cached && ' (served from cache: not called for this answer)'}
                </dd>
                <dt className="text-muted-foreground">Policy</dt>
                <dd className="font-mono text-xs">{lineage.policy || '—'}</dd>
              </dl>
              {lineage.links.length === 0 ? (
                <p className="text-sm text-muted-foreground">No passage was cited.</p>
              ) : (
                <ol className="grid gap-3" aria-label="Cited passages">
                  {lineage.links.map((link) => (
                    <li key={link.number} className="rounded-md border border-border px-3 py-2 text-sm">
                      <p className="flex flex-wrap items-baseline gap-x-3">
                        <span className="text-xs font-semibold text-binding">Source {link.number}</span>
                        <span className="font-mono text-xs break-all">{link.doc_id}</span>
                        <span className="text-xs text-muted-foreground">version {link.version}</span>
                      </p>
                      <p className="mt-1 font-mono text-xs text-muted-foreground">
                        passage {link.chunk_hash.slice(0, 12)} · document {link.content_hash.slice(0, 12)}
                      </p>
                      <p className="mt-2 line-clamp-3 font-serif">{link.passage}</p>
                    </li>
                  ))}
                </ol>
              )}
            </>
          )}
        </DialogContent>
      )}
    </Dialog>
  )
}
