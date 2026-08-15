# Publication reconciliation runbook

Use this runbook when the Overview page shows a publication under **Publication reconciliation**.
The system has evidence that a YouTube upload may have started or completed, but it cannot yet
prove the final remote state. It intentionally stops instead of starting a possible duplicate.

## Safety rules

- Work only from the reconciliation queue for the affected channel.
- Confirm the displayed YouTube account handle and account ID before taking action.
- Never paste an OAuth token, client secret, resumable-session URL, or database lease token into
  notes, logs, tickets, or chat.
- A missing search result is not proof that an upload is absent. YouTube indexing is eventually
  consistent.
- Do not reset publication rows or delete attempt history. The evidence is append-oriented.

## Normal recovery order

1. Select **Check YouTube again**. The server verifies the channel-bound credential, probes the
   encrypted resumable session when available, then searches the verified channel for the exact
   operation marker.
2. If the operation becomes `live`, no further action is needed. The publishing worker advances
   the video to `published` on its next tick.
3. If it becomes `uploading`, the stored session is resumable. The publishing worker resumes that
   same session; it does not initiate a new upload.
4. If it remains unresolved, wait for YouTube indexing and check again before considering manual
   resolution.

## Verify a known YouTube video

Use **Verify external video** only when you can see the intended upload in YouTube Studio.

1. Copy only the YouTube video ID, not a credential-bearing URL.
2. Submit the ID in the queue.
3. The server fetches the video through the row's verified channel account and requires both the
   exact channel ID and exact operation marker. A title match is never sufficient.
4. A successful verification records the remote ID and an immutable resolution event.

## Authorize a possible duplicate

This is the last resort when neither the resumable session nor marker search can prove the result.
It can create a second public video.

1. Reconfirm the account in YouTube Studio and compare it with the account shown in the queue.
2. Enter that exact account ID.
3. Enter the exact phrase `AUTHORIZE POSSIBLE DUPLICATE`.
4. Write a non-empty operational reason describing what was checked and why retry is justified.
5. Submit once. A concurrent or repeated submission returns a conflict and does not create another
   replacement operation.

The action records the prior and replacement operation IDs, retains all historical attempts, and
allows the publisher to initiate one new resumable upload.

## Abandon a publication

Use **Abandon** when the video should no longer be published. Provide a non-empty reason. The
operation moves to `removed`, the video remains held, and evidence is retained. This does not
delete any content already present on YouTube.

## Error handling

- `401`: sign in to the dashboard again.
- `409 publication is not awaiting reconciliation`: refresh the queue; another worker or operator
  resolved it.
- `409 verified YouTube account is unavailable`: repair and verify the channel credential before
  continuing.
- `409 YouTube reconciliation is unresolved`: wait and recheck. Do not infer absence.
- Repeated provider authorization errors: pause the channel and repair credentials. Do not rotate
  or expose credential ciphertext manually.

## Release verification

Offline verification:

```bash
make lint
make test
cd frontend && npm test -- --run && npm run build
```

PostgreSQL concurrency verification against a disposable database:

```bash
TEST_POSTGRES_URL=postgresql+psycopg://user:password@host/database \
  .venv/bin/pytest -q tests/test_postgres_leases.py tests/test_postgres_publications.py
```

The disposable database is dropped and recreated by the tests. Never point `TEST_POSTGRES_URL` at
production or a database containing data that must be retained.

Provider failure drills are not part of offline verification. They require explicit authorization,
a verified private or unlisted test target, and confirmation that real YouTube quota and external
state may be affected.
