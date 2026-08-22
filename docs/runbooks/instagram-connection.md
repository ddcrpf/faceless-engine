# Instagram Business connection runbook

Use this runbook to prepare an Instagram professional account for the first Faceless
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
- Use an operator-controlled Meta account and Instagram account. Do not ask
  another creator to grant access while the app is in Development Mode.
- Either **Business** or **Creator** works. Meta's Instagram Login path supports
  both for content publishing with no capability difference; earlier guidance
  suggesting Business-only described the Facebook Login path.
- Do not turn the Meta app Live or submit it for App Review for this owned-account
  setup. That would expand the access surface without helping this first Reel.
- The platform limit is **100 published posts in a rolling 24-hour
  period per account**. The planned cadence of one Reel per day is safely below
  it; stop if the Meta dashboard reports a different or lower applicable limit.

## Record names, not secrets

Create an operator-only connection record containing the following identifiers and
dates. Keep it in the approved secret manager or project operations record; do not
put credential values in source control.

| Item | Record as | Verification |
|---|---|---|
| Meta app | `META_APP_ID` and app dashboard URL | App remains in Development Mode. |
| Instagram account | `IG_USER_ID` and `IG_HANDLE` | Meta API lookup returns the same ID and username. |
| Long-lived token | `IG_LONG_LIVED_ACCESS_TOKEN` and expiry timestamp | Token debugger shows the intended account and required permissions. |
| Token refresh | `IG_TOKEN_EXPIRES_AT`, refresh owner, and alert destination | Alert fires before expiry. |

The long-lived token expires after **60 days**. Set an alert at least seven days
before `IG_TOKEN_EXPIRES_AT`; a failed refresh must alert the operator immediately.
Token rot is otherwise silent until a publish fails.

## Ordered setup

Verified against Meta's current documentation and the live App Dashboard on
2026-08-23. This uses **Instagram API with Instagram Login**, which needs no
Facebook Page. Do not follow guides describing a linked Page — those describe
the older Facebook Login path, and most 2024-era blog posts do not distinguish
the two.

1. **Convert the Instagram account to a professional account.**

   Business or Creator both work; there is no capability difference for content
   publishing on this path. Record the `IG_HANDLE`.

   Verify: Instagram Settings shows a "For professionals" section.

2. **Create the Meta app and select the Instagram use case.**

   In Meta for Developers, create an app and select the **Manage messaging &
   content on Instagram** use case. Then open **Use cases → Customize → API
   setup with Instagram login**.

   Verify: the page shows an **Instagram app name**, **Instagram app ID**, and
   **Instagram app secret**.

3. **Record the Instagram credentials, not the Facebook ones.**

   The Instagram app ID on that page is a *different app* from the Facebook App
   ID in **Settings → Basic**. Using the Facebook pair fails authentication in a
   way that looks like a rejected token.

   Record `INSTAGRAM_APP_ID`. Reveal the Instagram app secret with **Show** and
   place it directly in the approved secret manager as `INSTAGRAM_APP_SECRET`.

4. **Assign the Instagram Tester role.**

   **App roles → Roles → More → Instagram Testers → Add People**, entering the
   Instagram username. This is a distinct list from the app's ordinary Testers.

   Verify: the account appears in the Instagram Testers list.

5. **Accept the tester invitation from Instagram.**

   In Instagram: **Settings → Apps and websites → Tester invites → Accept**. The
   tab only appears once an invitation exists.

   Verify: the invitation shows as accepted in Meta for Developers. An
   unaccepted invitation cannot authorize the account, and fails silently.

6. **Add the publishing permissions.**

   **Use cases → Customize → Permissions and features**, and add:

   - `instagram_business_basic`
   - `instagram_business_content_publish`

   The **Add all required permissions** button on the setup page adds only the
   three *messaging* permissions and **skips `instagram_business_content_publish`**,
   which is the one Reels publishing depends on. Add it explicitly.

   Verify: both permissions show as added, with Standard Access.

7. **Generate the access token.**

   **API setup with Instagram login → 2. Generate access tokens → Add account**,
   log in to the Instagram account in the popup and authorize, then **Generate
   token**.

   Record the expiry as `IG_TOKEN_EXPIRES_AT`. If the token is short-lived (one
   hour), exchange it for a long-lived token (60 days, refreshable) using
   `INSTAGRAM_APP_SECRET`. Store the result only in the approved secret manager;
   never in a `.env` file, shell history, test fixture, or chat message.

   Verify: the token debugger shows the expected app, account, permissions, and
   expiry.

8. **Record the Instagram user identity.**

   Retrieve and record `IG_USER_ID` and confirm `IG_HANDLE` matches the account
   shown in Instagram. A handle alone is not sufficient — identity verification
   compares the ID.

9. **Check the publishing rate limit without publishing.**

   Query `GET /<IG_ID>/content_publishing_limit`. Instagram accounts are limited
   to **100** API-published posts per rolling 24 hours. Do not create a media
   container or publish during this check.

**No App Review is required for this.** Standard Access covers accounts you own
or manage. Advanced Access — which needs App Review and Business Verification —
is only required to connect *other people's* accounts, and is out of scope until
the product onboards a third party.

Webhooks (step 3 on the setup page) require a published app and are only needed
for the comments queue. Skip them.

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

- The intended account is a professional account and appears in Instagram Testers.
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
