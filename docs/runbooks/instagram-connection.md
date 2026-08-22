# Instagram Business connection runbook

Use this runbook to prepare an Instagram Business account for the first Faceless
Engine Reel. It is for an account owned by the operator. Keep the Meta app in
**Development Mode** throughout this procedure; an app used only by its owner and
its listed testers does not need App Review.

This runbook prepares the external account. Connecting it to a Faceless Engine
project starts only after the Phase 2 Instagram credential routes and platform
gate are released.

## Safety rules

- Never paste an access token, app secret, client secret, or credential ciphertext
  into a terminal transcript, ticket, commit, chat, or this document. Use variable
  names only.
- Use an operator-controlled Meta account, Facebook Page, and Instagram account.
  Do not ask another creator to grant access while the app is in Development Mode.
- Choose an **Instagram Business** account. Do not use Creator: Meta guidance has
  differed by API path, while Business is the supported account type for this
  production path.
- Do not turn the Meta app Live or submit it for App Review for this owned-account
  setup. That would expand the access surface without helping this first Reel.
- The platform limit for this project is **25 published posts in a rolling 24-hour
  period per account**. The planned cadence of one Reel per day is safely below
  it; stop if the Meta dashboard reports a different or lower applicable limit.

## Record names, not secrets

Create an operator-only connection record containing the following identifiers and
dates. Keep it in the approved secret manager or project operations record; do not
put credential values in source control.

| Item | Record as | Verification |
|---|---|---|
| Meta app | `META_APP_ID` and app dashboard URL | App remains in Development Mode. |
| Facebook Page | `FACEBOOK_PAGE_ID` and Page URL | The Page shows the intended Instagram account as linked. |
| Instagram account | `IG_USER_ID` and `IG_HANDLE` | Meta API lookup returns the same ID and username. |
| Long-lived token | `IG_LONG_LIVED_ACCESS_TOKEN` and expiry timestamp | Token debugger shows the intended account and required permissions. |
| Token refresh | `IG_TOKEN_EXPIRES_AT`, refresh owner, and alert destination | Alert fires before expiry. |

The long-lived token expires after **60 days**. Set an alert at least seven days
before `IG_TOKEN_EXPIRES_AT`; a failed refresh must alert the operator immediately.
Token rot is otherwise silent until a publish fails.

## Ordered setup

1. **Confirm ownership and enable two-factor authentication.**

   Sign in to the Instagram account and the Facebook account that administers the
   Page. Record the intended `IG_HANDLE`. Confirm the operator can receive both
   accounts' security challenges before changing their connection.

2. **Convert the Instagram account to Business.**

   In the Instagram mobile app, open the professional-account controls and switch
   the account type to Business. Complete the category and contact prompts with
   the operator's approved information.

   Verify: Instagram account settings identify the account as a Business account,
   not Creator or Personal.

3. **Create a dedicated Facebook Page.**

   In Facebook, create a Page for this Instagram identity. Use a Page that the
   operator administers; do not attach the account to an unrelated Page merely to
   satisfy the API requirement.

   Verify: the operator's Facebook account has full control of the Page, and the
   Page URL and `FACEBOOK_PAGE_ID` are recorded.

4. **Link the Page and Instagram Business account.**

   From the Page's connected-account settings or Meta Business Suite, connect the
   Instagram Business account to that Page. Complete the Instagram sign-in and
   confirmation prompt.

   Verify both directions:

   - Facebook Page settings list the exact `IG_HANDLE` as its connected Instagram
     account.
   - Instagram's professional account settings list the expected Facebook Page.

   If either side is missing, unlink only the incomplete pairing and repeat this
   step. Do not proceed with a similarly named Page or account.

5. **Create the Meta app and add the Instagram Graph API product.**

   In Meta for Developers, create an operator-owned app appropriate for a
   business integration. Add the Instagram Graph API / Instagram publishing
   product and complete only the required basic app settings. Record
   `META_APP_ID`; keep the app secret in the approved secret manager.

   Verify: the dashboard lists the Instagram product and the app mode is
   **Development**, not Live.

6. **Add the owned Instagram account as an Instagram Tester.**

   In the Meta app roles or Instagram product setup, invite the exact
   `IG_HANDLE` as an Instagram Tester. Sign in to Instagram with that account and
   accept the invitation. Confirm the invitation status changes to accepted in
   Meta for Developers.

   Verify: the tester is accepted and the app is still in Development Mode. An
   unaccepted invitation cannot authorize the account.

7. **Authorize only the publishing permissions the owned account needs.**

   Follow the current Instagram Graph API setup in the Meta dashboard to issue a
   short-lived token for the accepted tester. Request the permissions needed to
   read the linked Page and publish Reels, including `instagram_basic`,
   `instagram_content_publish`, `pages_show_list`, and
   `pages_read_engagement` when the selected Graph API setup requests them.

   Verify: Meta's token debugger shows the expected app, accepted tester, required
   permissions, and an expiry. If the account or app shown is not the intended
   one, discard the token through Meta and restart this step.

8. **Exchange for and protect a long-lived token.**

   Use Meta's documented token-exchange flow to convert the short-lived tester
   token to a long-lived token. Store the result only as
   `IG_LONG_LIVED_ACCESS_TOKEN` in the approved secret manager; record its expiry
   as `IG_TOKEN_EXPIRES_AT`. Do not place it in a `.env` file, shell history, test
   fixture, browser application, or source repository.

   Verify: the token debugger identifies it as long-lived, shows the expected
   expiry (up to 60 days), and retains the permissions from step 7.

9. **Resolve and record the Instagram user identity.**

   With the long-lived token, use the current Graph API account lookup documented
   by Meta to retrieve the Instagram account ID and username. Record the returned
   values as `IG_USER_ID` and `IG_HANDLE`.

   Verify: `IG_HANDLE` exactly matches the account displayed in Instagram, and
   `IG_USER_ID` is the ID that Meta returns for that same account. A handle alone
   is not sufficient for publishing or identity verification.

10. **Perform a no-publish API check.**

    Before any Reel is scheduled, use Meta's API tools to confirm the token can
    read the account identity and its publishing-limit status. Do not create a
    media container or publish during this check.

    Verify: the identity matches step 9 and the reported 24-hour publish usage
    leaves room for the planned test Reel. A permission, token, or account mismatch
    returns this runbook to step 6, 7, or 9 respectively.

## Hand-off to Faceless Engine

After the Phase 2 connection endpoints are released, the project operator should:

1. Create the dedicated Instagram project and its backing channel; one project
   represents one social account.
2. Import `IG_LONG_LIVED_ACCESS_TOKEN` through the authenticated Instagram
   credential import endpoint. The endpoint must return status metadata only,
   never the token.
3. Invoke the authenticated Instagram credential verification endpoint and confirm
   its returned account ID and handle match `IG_USER_ID` and `IG_HANDLE` exactly.
4. Set `STORAGE_PUBLIC_URL` to the public object-storage endpoint used to generate
   temporary presigned render URLs. Meta must be able to retrieve the Reel from
   that URL; the bucket itself remains private.
5. Run `engine preflight --channel <channel-id>` and resolve every blocking result
   before activating the channel or scheduling a Reel.

The first automated publish must be a deliberately approved Reel. It creates a
Meta media container before publication; never retry a lost publish response by
creating a second container. Follow the publication reconciliation procedure once
it is extended for Instagram.

## Troubleshooting

| Symptom | Likely cause | Safe response |
|---|---|---|
| Instagram account is absent from Meta setup | It is Personal, not Business, or the Page link is incomplete. | Repeat steps 2–4 and verify both sides of the link. |
| Tester cannot authorize | The invitation was not accepted, the wrong Instagram login was used, or the app is Live. | Recheck step 6; keep the app in Development Mode. |
| Identity lookup returns another account | Token belongs to the wrong tester or Page pairing. | Revoke/discard the token in Meta; do not import it; repeat steps 6–9. |
| Credential verification fails after a working setup | Token expired, refresh failed, or permissions changed. | Reissue or refresh through Meta, update the secure credential record, and verify again. |
| Meta cannot fetch the rendered video | The presigned URL is not public from Meta's network or has expired. | Repair `STORAGE_PUBLIC_URL` / presigning and rerun preflight; do not expose the bucket. |
| Publishing quota is exhausted | Recent API-published posts reached Meta's rolling window. | Wait for the window to clear; do not bypass the limit with manual retries. |

## Completion record

Mark OP-3 complete only when all of the following are true:

- The intended account is Business and linked to the intended Facebook Page.
- The Meta app is in Development Mode and the account has accepted its Instagram
  Tester invitation.
- `IG_USER_ID`, `IG_HANDLE`, and the long-lived token expiry are recorded without
  exposing the token value.
- The no-publish API check confirms the expected account and available capacity.
- The Faceless Engine credential verification and channel preflight have passed
  after the dependent Phase 2 tasks are released.

For the current provider-specific UI and token steps, consult Meta's official
[Instagram API content-publishing guide](https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/content-publishing)
before acting; Meta changes dashboard labels and permission names over time.
