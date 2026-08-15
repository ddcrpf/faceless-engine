import type { CredentialStatus as Credential } from '../../lib/api'

export default function CredentialStatus({ credential }: { credential: Credential | null }) {
  if (!credential) {
    return <p className="text-sm text-on-surface-variant">No YouTube account connected.</p>
  }
  return (
    <div className="rounded-xl border border-outline-variant/60 bg-surface-container-low p-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <p className="font-label-caps text-label-caps text-on-surface-variant">YouTube identity</p>
          <p className="mt-1 font-medium text-ink">
            {credential.account_handle || credential.account_id || 'Pending verification'}
          </p>
        </div>
        <span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${
          credential.verified_at
            ? 'bg-tertiary-fixed text-on-tertiary-fixed-variant'
            : 'bg-primary-fixed text-on-primary-fixed-variant'
        }`}>
          {credential.verified_at ? 'Verified' : credential.status}
        </span>
      </div>
      <p className="mt-3 text-xs text-on-surface-variant">
        Project {credential.project_id || '—'} · {credential.scopes.length} scopes
      </p>
    </div>
  )
}
