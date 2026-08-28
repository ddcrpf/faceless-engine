# Instagram connection runbook

Use this runbook to connect an Instagram professional account that the operator
owns or manages. It uses the Instagram API with Instagram Login and the
channel-scoped encrypted credential flow already implemented in Faceless
Engine.

Meta changes dashboard labels, permissions, limits, and token behavior. Before a
live connection, compare this procedure with Meta's current
[Instagram Platform documentation](https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login)
and [official API collection](https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api).

## Safety

- Never paste access tokens, app secrets, encryption keys, credential
  ciphertext, or signed media URLs into source, tickets, commits, chat, or
  ordinary logs.
- Use a professional Instagram account. Personal accounts cannot publish
  through this API.
- Use Standard Access only for accounts owned or managed by the app operator.
  Connecting third-party customer accounts requires a separately reviewed
  access and onboarding path.
- Verify the numeric Instagram account ID, not only the mutable handle.
- Store token expiry and refresh responsibility. Treat an unknown expiry as an
  operational defect.
- Query the current content-publishing limit from Meta rather than relying on a
  number copied into this runbook.
- Do not configure comment or messaging permissions. Those capabilities are not
  part of the visible product.

## Provider prerequisites

Prepare these outside Faceless Engine:

1. Convert the intended account to an Instagram professional account.
2. Create or select the operator-controlled Meta app.
3. Configure Instagram API with Instagram Login.
4. Add the intended account through the correct app role or owned-account flow.
5. Request only the permissions needed for identity and content publishing:
   `instagram_business_basic` and
   `instagram_business_content_publish`.
6. Generate the appropriate Instagram user access token.
7. Record the numeric account ID, handle, granted scopes, and expiry in the
   approved secret-management workflow.
8. Confirm the rendered media can be fetched from the public signed URL that
   Meta will receive. The storage bucket itself remains private.

Business and Creator accounts are both professional accounts supported by the
Instagram Login path for ordinary media publishing. Verify format-specific
restrictions in current Meta documentation before adding a new stream.

## Connect in Faceless Engine

1. Sign in through Google and open the intended project.
2. Create or select the Instagram-backed channel. Its enabled platform must be
   Instagram; do not create a YouTube backing project for it.
3. Import the token through the authenticated Instagram credential flow. The
   request includes the expected account ID, safe handle, expiry, and scopes.
4. Verify the credential. Verification must call Meta and compare the returned
   account identity with the intended account.
5. Return to the project home and confirm the real Instagram handle or account
   ID appears. A hard-coded connection label is not sufficient.
6. Run:

   ```bash
   engine preflight --channel <channel-id>
   ```

7. Resolve every blocking preflight result before activation or paid work.

The API returns safe status and account identity only. It never returns the
stored token or credential ciphertext.

## First publication

The first publication must be deliberately reviewed and approved.

1. Confirm the project and channel both show the intended Instagram identity.
2. Confirm the render meets Meta's current media requirements.
3. Confirm the signed media URL is reachable externally for long enough to
   create and process the container.
4. Confirm the current publishing-capacity endpoint reports available capacity.
5. Publish once.

Faceless Engine persists the container before requesting publication. If a
response is lost after container creation or publication, do not create another
container manually. The publishing worker reconciles the stored container state
first.

The current creator-facing operator reconciliation endpoints remain
YouTube-specific. Instagram has automatic container-based reconciliation in the
worker, but a symmetric manual operator contract must be implemented before the
UI offers Instagram-specific manual resolution actions.

## Credential lifecycle

- Refresh or replace the token before expiry through the authenticated import
  flow.
- Verify identity again after every replacement.
- Revoke the credential when the project should no longer publish.
- A revoked, expired, unverifiable, or wrong-account credential blocks
  activation and publishing.
- Never repair a credential by editing ciphertext or database metadata.

## Troubleshooting

| Symptom | Safe response |
|---|---|
| Account is unavailable during authorization | Confirm it is professional and belongs to the intended app role or owned-account setup. |
| Publishing permission is absent | Reauthorize with the exact current content-publishing scope; do not add comment or messaging scopes as a workaround. |
| Identity verification returns another account | Revoke or discard the token and repeat authorization with the intended account. |
| Credential worked and later fails | Check expiry, granted scopes, app access, and account status; replace securely and verify again. |
| Meta cannot fetch the video | Repair the signed public media URL or its lifetime; do not expose the storage bucket. |
| Container remains in progress | Wait and query its status at Meta's recommended cadence. Do not create a second container. |
| Container is expired or failed | Preserve the operation evidence and let the durable publication flow decide whether a fresh attempt is safe. |
| Publishing capacity is exhausted | Wait for the provider window to clear. Do not bypass it with duplicate attempts. |

## Completion evidence

A connection is complete only when:

- the project and channel are Instagram-backed;
- the encrypted credential status is connected and unexpired;
- live identity verification returns the intended account ID;
- the project home shows that same safe identity;
- preflight passes;
- no secret value appears in application responses or operator notes.

A publication capability is proven only by a controlled real-provider smoke,
not by offline tests.
