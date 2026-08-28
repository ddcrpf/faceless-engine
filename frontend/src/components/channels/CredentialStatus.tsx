import type { CredentialStatus as Credential } from '../../lib/api'

interface CredentialStatusProps {
  credential: Credential | null
  // True when the channel has a credential row this deployment cannot
  // decrypt (CREDENTIAL_KEYS_JSON unset), as opposed to no credential ever
  // having been configured. Collapsing those two into the same "not
  // connected" message would misreport a working credential as absent.
  unreadable?: boolean
}

export default function CredentialStatus({ credential, unreadable }: CredentialStatusProps) {
  if (unreadable) {
    return (
      <p role="alert" className="text-sm font-medium text-error">
        Credentials unreadable — check CREDENTIAL_KEYS_JSON
      </p>
    )
  }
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
      {credential.expires_at && (
        <p className="mt-3 text-xs text-on-surface-variant">
          Connection expires {new Date(credential.expires_at).toLocaleDateString()}
        </p>
      )}
    </div>
  )
}
