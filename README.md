# Fluxer random-sentence selfbot

A zero-dependency Python script that sends one randomly generated sentence
to a Fluxer channel as your own user account and deletes it again as soon
as Fluxer confirms the send, run on a schedule by GitHub Actions. No bot account, no gateway connection, no third-party packages:
two REST calls per run (send, then delete).

Fluxer allows harmless automation of your own account. Spam, raids, bulk
scraping, and evading bans, moderation, or rate limits are not allowed, so
only point this at a channel where automated sentences are welcome.

## Limits

- Free user accounts can send messages of up to **2,000 characters**.
  Generated sentences are roughly 100–170 characters, and the script
  refuses to send anything over 2,000 characters.
- The workflow runs **hourly** (minute 17, UTC) once enabled, plus manual
  runs from the Actions tab. GitHub scheduled workflows can be delayed
  under load and are disabled in public repositories after 60 days without
  repository activity.

## Setup

Nothing account-specific is stored in this repository. Configuration lives
in GitHub Actions secrets and one repository variable.

1. In this repository, go to **Settings → Secrets and variables → Actions**
   and add these repository secrets:
   - `FLUXER_USER_TOKEN` — your Fluxer user session token (starts with
     `flx_`). Treat it like a password: anyone holding it can act as your
     account. Never commit it, paste it into an issue, or put it in a log.
   - `FLUXER_CHANNEL_ID` — the numeric ID of the target channel.
   - `FLUXER_INSTANCE_ORIGIN` — optional; only for a self-hosted instance,
     for example `https://chat.example.com`. Leave unset for hosted Fluxer.
2. Test without sending: **Actions → Send random sentence → Run workflow**,
   with **dry_run** checked.
3. Send one real test message: run the workflow again with **dry_run**
   unchecked. The sentence is deleted again immediately after Fluxer
   accepts it, so success is the workflow log line "Message sent and
   deleted" rather than a message staying in the channel.
4. Enable the hourly schedule: in **Settings → Secrets and variables →
   Actions → Variables**, add `FLUXER_SELFBOT_ENABLED` with the value
   `true`. Until this variable exists, scheduled runs do nothing, so
   adding the secrets alone never starts sending.
5. To stop: set `FLUXER_SELFBOT_ENABLED` to anything other than `true`, or
   disable the workflow in the Actions tab. To revoke access entirely,
   log out the Fluxer session the token belongs to.

## How it works

`send_random_sentence.py`:

1. Generates a sentence locally from template word banks (ASCII only, no
   mentions, no links).
2. Fetches `/.well-known/fluxer` on the instance origin and uses
   `endpoints.api_public` as the API base URL.
3. Sends `POST /v1/channels/{channel_id}/messages` with the user session
   token in the `Authorization` header (no `Bot` prefix),
   `allowed_mentions` set to notify nobody, embeds suppressed, and a
   nonce that is reused across retries so a retry cannot double-post.
4. Deletes the message with
   `DELETE /v1/channels/{channel_id}/messages/{message_id}` once the send
   is confirmed, and only reports success after the delete is confirmed
   too. A message that was sent but could not be deleted is an error.
5. Retries only on `429` (honouring `retry_after`) and `5xx`/network
   errors, at most 3 attempts per call. Other rejections fail immediately.
6. Logs only the HTTP status, a safe error code, and the message length —
   never the token, channel ID, response body, or message ID. This
   matters because the repository and its Actions logs are public.

The send workflow has no `pull_request` trigger, so forked pull requests
cannot reach the secrets, and it runs with `contents: read` permission
only.

## Local use

```sh
python3 send_random_sentence.py --dry-run   # generate only, send nothing
python3 -m unittest -v                      # run the tests
```

To send from your own machine, set `FLUXER_USER_TOKEN` and
`FLUXER_CHANNEL_ID` in your environment and run
`python3 send_random_sentence.py`. Keep the token out of shell history and
files you might commit.

## Changing the schedule or sentence style

- Schedule: edit the `cron` line in
  `.github/workflows/send-random-sentence.yml`. GitHub's shortest
  scheduled interval is 5 minutes.
- Sentences: edit the word banks at the top of `send_random_sentence.py`.
  The 2,000-character cap is enforced regardless.

## Licence

MIT. See [LICENSE](LICENSE).
