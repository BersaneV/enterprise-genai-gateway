import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import type { Citation } from '@/lib/api'

/** Light Markdown cleanup so passages read as prose: no heading hashes or bold asterisks. */
function plain(text: string): string {
  return text
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/\*\*(.+?)\*\*/g, '$1')
    .replace(/\n{2,}/g, '\n')
    .trim()
}

function Excerpt({ citation }: { citation: Citation }) {
  const passage = plain(citation.text)
  const context = citation.parent_text ? plain(citation.parent_text) : passage
  const at = context.indexOf(passage)
  if (at < 0) return <p className="whitespace-pre-line"><mark className="marker">{passage}</mark></p>
  return (
    <p className="whitespace-pre-line">
      {context.slice(0, at)}
      <mark className="marker text-foreground">{passage}</mark>
      {context.slice(at + passage.length)}
    </p>
  )
}

export function SourceSheet({ citation, onClose }: { citation: Citation | null; onClose: () => void }) {
  return (
    <Dialog open={citation !== null} onOpenChange={(open) => !open && onClose()}>
      {citation && (
        <DialogContent
          className="top-0 right-0 left-auto h-dvh max-h-dvh w-full translate-x-0 translate-y-0 content-start gap-5 overflow-y-auto rounded-none border-l border-border bg-paper p-6 shadow-[-12px_0_32px_-16px_oklch(0.31_0.065_256/0.35)] sm:max-w-xl data-open:slide-in-from-right-8 data-open:zoom-in-100 data-closed:slide-out-to-right-8 data-closed:zoom-out-100"
          aria-describedby="source-meta"
        >
          <DialogHeader className="gap-1 pr-8 text-left">
            <p className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">
              Source {citation.number}
            </p>
            <DialogTitle className="font-mono text-sm font-normal break-all">{citation.doc_id}</DialogTitle>
            <DialogDescription id="source-meta" className="text-xs">
              Relevance {citation.score.toFixed(2)}
              {citation.metadata.domain ? ` · ${citation.metadata.domain}` : ''}
              {citation.metadata.version ? ` · version ${citation.metadata.version}` : ''}
              {citation.metadata.author ? ` · ${citation.metadata.author}` : ''}
            </DialogDescription>
          </DialogHeader>
          <div className="border-t border-border pt-5 font-serif text-[1.0625rem] leading-relaxed">
            <Excerpt citation={citation} />
          </div>
          <p className="text-xs text-muted-foreground">
            The highlighted passage is the exact text retrieved from the index; the surrounding text
            is its section for context.
          </p>
        </DialogContent>
      )}
    </Dialog>
  )
}
