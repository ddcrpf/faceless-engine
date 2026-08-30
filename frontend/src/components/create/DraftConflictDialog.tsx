import {
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
} from '@mui/material'

/**
 * The stale-draft decision. It states the version that won, using the revision
 * the API returned rather than a guess, and never overwrites it silently.
 */
export function DraftConflictDialog({
  latestRevision,
  onReload,
  onReapply,
}: {
  latestRevision: number | null
  onReload: () => void
  onReapply: () => void
}) {
  return (
    <Dialog open={latestRevision !== null} onClose={onReload} aria-labelledby="draft-conflict-title">
      <DialogTitle id="draft-conflict-title">This brief changed somewhere else</DialogTitle>
      <DialogContent>
        <DialogContentText>
          {`Someone else, or another tab, saved this brief while you were editing. Version ${latestRevision} is the one that was kept.`}
        </DialogContentText>
        <DialogContentText sx={{ mt: 2 }}>
          Load that version, or apply your edit on top of it. Your text is not lost either way.
        </DialogContentText>
      </DialogContent>
      <DialogActions>
        <Button onClick={onReload}>Reload the saved version</Button>
        <Button variant="contained" onClick={onReapply}>
          Apply my edit on top
        </Button>
      </DialogActions>
    </Dialog>
  )
}
