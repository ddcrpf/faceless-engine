# Publication reconciliation runbook

Use this runbook when Faceless Engine cannot prove whether a YouTube or
Instagram publication completed. The safe default is to stop. An uncertain
remote outcome must be reconciled before another public upload begins.

## Safety

- Confirm the project, platform, account handle, and numeric account ID before
  acting.
- Never paste OAuth tokens, client secrets, credential ciphertext, resumable
  sessions, container URLs, signed media URLs, or worker leases into notes,
  tickets, logs, or chat.
- Do not reset publication rows, delete attempts, or clear holds directly.
- A missing search result is not proof that a publication is absent.
- Never substitute a title, caption, or handle match for verified account and
  operation evidence.
- Provider drills and risky retries require explicit authorization.

## Platform recovery models

### YouTube

YouTube reconciliation checks the encrypted resumable upload session first.
When necessary it searches the verified channel for the exact durable operation
marker.

Possible safe outcomes:

- `live`: the exact remote video was found and recorded;
- `uploading`: the existing upload session can resume;
- `reconciliation_required`: the result remains uncertain and stays held.

### Instagram

Instagram reconciliation is container-first. The stored Meta container is the
operation evidence.

Possible safe outcomes:

- published container: record the corresponding media as live;
- finished but unpublished container: resume by publishing that same container;
- failed or expired container: record a definite failed outcome before deciding
  whether a new attempt is allowed;
- missing or still-processing container: remain unresolved.

Faceless Engine must not create a replacement container merely because a
publish response was lost.

## Current product boundary

Automatic worker reconciliation exists for both YouTube and Instagram.

The authenticated manual operator endpoints currently instantiate the YouTube
client and support YouTube-specific marker and resumable-session verification.
Therefore:

- the UI may offer manual verify-external, retry-with-risk, and related actions
  only for YouTube;
- an Instagram incident may show its held status and safe evidence, but must not
  reuse YouTube actions or labels;
- Instagram manual resolution remains unavailable until a symmetric
  platform-aware backend contract exists.

This limitation must be shown honestly rather than hidden behind a control that
cannot work.

## YouTube recovery order

1. Open Publication reconciliation for the affected project.
2. Confirm the displayed YouTube account identity.
3. Select **Check YouTube again**.
4. If the operation becomes `live`, stop.
5. If it becomes `uploading`, allow the publisher to resume the stored
   session. Do not start a new upload.
6. If it remains unresolved, wait for provider indexing and check again.

## Verify a known YouTube video

Use **Verify external video** only when the intended upload is visible in the
verified YouTube account.

1. Submit only the remote video ID.
2. The backend fetches it through the channel-bound credential.
3. It requires the exact channel account and operation marker.
4. Success records the remote identity and an immutable resolution event.

## Authorize a possible duplicate

This is the last resort. It may create another public video.

1. Reconfirm the account in YouTube Studio.
2. Enter the exact account ID shown by the verified credential.
3. Enter `AUTHORIZE POSSIBLE DUPLICATE`.
4. Record what was checked and why a new attempt is justified.
5. Submit once.

The action retains the original operation and attempts, creates an attributable
replacement operation, and permits only one new upload attempt.

## Abandon

Abandon when the item should no longer publish. Provide a reason. The operation
moves to a removed state while its evidence remains.

Abandoning Faceless Engine's operation does not delete media that may already
exist remotely. Check the verified platform account separately.

## Error handling

- Authentication error: sign in again.
- Publication no longer awaiting reconciliation: refresh; another worker or
  operator resolved it.
- Verified account unavailable: repair and verify the channel credential.
- Provider result unresolved: wait and recheck; do not infer absence.
- Repeated authorization failure: pause the channel and repair credentials.
- Instagram manual action unavailable: leave the item held until the automatic
  container path resolves it or a platform-aware operator contract is shipped.

## Verification

```bash
make test
make lint
cd frontend
npm test
npm run build
```

PostgreSQL concurrency evidence requires a disposable database:

```bash
TEST_POSTGRES_URL=postgresql+psycopg://... \
  .venv/bin/pytest -q tests/test_postgres_leases.py tests/test_postgres_publications.py
```

Never point those tests at production. Offline verification does not prove a
real provider recovery; any live drill requires explicit authorization and a
private or unlisted test target.
