# Private-beta bootstrap runbook

Use this runbook once, to take a running single-operator deployment to invitation-only
private-beta access. It covers the `e2c4d6f8a1b3` migration, the two owner accounts, and the
switch to `AUTH_MODE=private_beta`.

Every step is reversible by configuration until step 8. Do not skip the verification steps:
enabling private-beta auth before both owners can sign in locks everyone out of the dashboard.

## Safety rules

- Run the bootstrap commands from an operator shell only. Neither command has an HTTP endpoint,
  and neither may be exposed as one.
- Never paste a secret value into this runbook, a ticket, a commit, or chat. Only the variable
  *names* below belong in written procedure.
- The migration creates no memberships on purpose. A migrated project has no owner until you run
  step 5, so a partial rollout cannot silently hand someone another project.
- Do not run an Alembic downgrade against production to roll back. Roll back the deployment
  image and configuration instead; see "Rollback".
- `private-beta-bootstrap-user` never sets a Google subject. The subject binds on the user's first
  verified sign-in, so a bootstrap row cannot pre-claim an identity.

## Required secret and configuration names

Set these in the Northflank secret group `app-secrets` before step 7. Values never appear here.

```
GOOGLE_OAUTH_CLIENT_ID
GOOGLE_OAUTH_CLIENT_SECRET
GOOGLE_OAUTH_REDIRECT_URI
SECRET_KEY
AUTH_MODE
FRONTEND_ORIGINS
```

`AUTH_MODE` stays at its current value until step 8. `AUTH_MODE=dev` is refused outside local
SQLite development and must never be set on Northflank.

`FRONTEND_ORIGINS` is a comma-separated origin list for CORS and defaults to
`http://localhost:5173`. Sessions are cookie-borne, so it must name exact origins; a wildcard
with credentials is neither accepted by browsers nor allowed here.

These two must already be present on the API service, and now matter more than they did:

```
CREDENTIAL_KEYS_JSON
CREDENTIAL_ACTIVE_KEY_VERSION
```

Session verification constructs the credential cipher on **every authenticated request**, not
only during OAuth. If either is missing or malformed on the API service, every authenticated
request fails — the symptom is a total outage, not a degraded credential screen. Confirm both
are set and readable before step 8.

## Ordered actions

1. **Take a database backup.** Snapshot the `postgres` addon and record the snapshot identifier.
   Do not continue until the snapshot reports complete. Every later step is recoverable from it.

2. **Confirm the current revision.** From the deployed image:

   ```bash
   alembic current
   ```

   Expect `0122b688c35b`. A different revision means this runbook does not apply yet.

3. **Run the migration.**

   ```bash
   alembic upgrade head
   alembic current
   ```

   Expect `e2c4d6f8a1b3 (head)`. The migration creates one `youtube` project per existing
   channel, sets `channels.project_id`, and creates `youtube_short` enabled plus
   `youtube_longform` disabled for each. Channel, video, publication, credential, and
   `script_versions` rows are untouched.

4. **Bootstrap both owner emails.** Run once per owner, with the exact Google account address:

   ```bash
   python -m engine.cli private-beta-bootstrap-user --email OWNER_ONE_EMAIL --display-name "Owner One"
   python -m engine.cli private-beta-bootstrap-user --email OWNER_TWO_EMAIL --display-name "Owner Two"
   ```

   The command prints the normalized email and the new user ID. It is idempotent: re-running
   leaves the existing row untouched and exits 0. It prints no credential or session value.

5. **Assign both owners to the legacy projects.** Run once per owner:

   ```bash
   python -m engine.cli private-beta-assign-legacy-projects --email OWNER_ONE_EMAIL
   python -m engine.cli private-beta-assign-legacy-projects --email OWNER_TWO_EMAIL
   ```

   Each run prints the project IDs it assigned and the count. Re-running assigns nothing and
   exits 0. The command reads channels and never writes them.

   If it exits 1 with `no bootstrapped private-beta user for ...`, step 4 did not run for that
   address. Fix the address and repeat step 4.

6. **Verify the bridge before touching auth.** Confirm every channel has exactly one project and
   at least one member, and that publishing history survived:

   ```sql
   SELECT COUNT(*) FROM channels WHERE project_id IS NULL;                    -- expect 0
   SELECT COUNT(*) FROM channels c
     LEFT JOIN project_members m ON m.project_id = c.project_id
    WHERE m.id IS NULL;                                                       -- expect 0
   SELECT COUNT(*) FROM publications;                                         -- expect unchanged
   ```

   A non-zero result in either of the first two queries means step 4 or step 5 is incomplete.
   Stop and finish them before continuing.

7. **Configure Google secrets.** Patch the secret names listed above into `app-secrets`:

   ```bash
   northflank patch secret --projectId faceless-engine --secretId app-secrets
   ```

   with body `{"secrets": {"variables": {"NAME": "value"}}}`. Set `GOOGLE_OAUTH_REDIRECT_URI` to
   the deployed callback URL and register that exact URL in the Google Cloud OAuth client.
   Redeploy so the services pick the values up. Leave `AUTH_MODE` unchanged for now.

8. **Verify with two browsers, then enable private-beta auth.** This is the first irreversible
   step for users, so verify first:

   - Owner one signs in in one browser profile; owner two in a second, separate profile.
   - Each reaches the dashboard and sees the migrated project.
   - A third, un-bootstrapped Google account is refused with 403 and creates no user row.

   **There is no sign-in button in the shipped React UI yet.** The frontend still routes `/login`
   to the old shared-password page, and that endpoint now returns 405. Start each sign-in by
   opening `https://<host>/api/auth/google/start` directly. Building the real sign-in screen
   belongs to the Lovable frontend work, not to this rollout.

   Only after all three hold, set `AUTH_MODE=private_beta` and redeploy. Confirm both owners can
   still sign in after the redeploy.

## Rollback

Roll back by configuration and image, never by database downgrade against production data.

1. Restore the previous `AUTH_MODE` value and redeploy. Shared-password access returns and the
   project tables are simply unused.
2. If the deployed image must also be reverted, redeploy the previous image tag. The
   `e2c4d6f8a1b3` tables are additive and `channels.project_id` is nullable, so the older code
   runs against the migrated schema unchanged.
3. Only if the migration itself is proven at fault, restore the step 1 snapshot into a new
   database and repoint `DATABASE_URL`. Do not run `alembic downgrade` on the live database:
   the reverse migration is proven on disposable test databases, not on production history.

Record in `MASTER_TRACKER.md` which step you reached, the snapshot identifier, and the result of
the step 6 queries.

## What the pre-rollout verification proved

Run on a disposable SQLite database seeded with a legacy two-channel production shape
(channels, topics, videos, `script_versions`, a live publication, and an encrypted credential
row), on 2026-08-21:

- `alembic upgrade head` reports `e2c4d6f8a1b3 (head)`.
- Every legacy table survives; 2 channels, 0 with a NULL `project_id`, 2 distinct project IDs.
- A second channel cannot claim an already-used `project_id` (`IntegrityError`), so the
  one-project-per-channel bridge is enforced by the database, not by convention.
- Both bootstrap commands are idempotent; the second `assign-legacy-projects` run reports
  `0 legacy project(s)`.
- After bootstrap, 0 channels have a project without a member, and no user row carries a
  `google_subject`.
- Streams: `youtube_short` enabled and `youtube_longform` disabled for every migrated project.
- The publication (`op1`, `live`), the `script_versions` row, and the credential row are
  unchanged.
- Against the migrated database, a bootstrapped owner sees both projects and both channels; an
  authenticated non-member sees an empty project list, empty channel list, 404 on a real channel
  and asset, a zeroed board, and no channel name anywhere in the 404 body.

This is evidence from a disposable copy. It does not substitute for step 6 against the real
database.
