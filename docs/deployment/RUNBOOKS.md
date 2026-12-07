# Runbooks

What to do when something has to be done, or breaks. Each entry: what you see, what to run, how you
know it worked. Commands run as root on the machine that runs the service, unless they say otherwise.

```bash
cd /opt/vagent/current                       # the live release
journalctl -u vagent -n 200 --no-pager       # the service's log
curl -s localhost:8000/health/ready          # what is missing, what is degraded
systemctl restart vagent                     # a changed setting takes effect; see Change a setting
```

Settings are in `/etc/vagent/vagent.env` (root only; names in `deploy/vagent.env.example`). A restart ends
open voice sessions (the widget reconnects to the same conversation) and gives typed turns 20 s to finish.

## Reading the state of the service
| Question | Answer |
|---|---|
| Is the process alive? | `/health/live` answers 200; it does no other work |
| Can it serve? | `/health/ready` answers 200. 503 names what is `missing`: `database` (unreachable, or not at the schema this release needs), `model`, `sites`, `catalogs`, `retrieval`, `turns` |
| Is anything down while it serves? | `degraded` in the same answer: `model:cheap` or `model:strong` (its provider just failed, left alone for 30 s), `voice:native` or `voice:cascade` (a minute), `livekit` (no connection). It never turns the answer into a 503: a restart or rollback does not bring a provider back |
| What happened to one request? | its `x-request-id` is on every log line of that request and in the turn ledger (`request_id`), which has the session, site, role, model, tools, workflow, cost and error |
| What did it cost? | `.venv/bin/vagent-usage --by site --days 1` as the service user with its settings (or `--ledger FILE`); also `session`, `lane`, `tier`, `model` |

Once a day, look at: `/health/ready`, `systemctl list-timers 'vagent-*'`, `systemctl --failed`, disk space,
`vagent-usage --days 1`, and the count of `turn failed` and `turn limited` in the log.

## Release and data

### Deploy
1. The commit is on `main` and its tests are green. Unpack it: `git archive <commit> | tar -x -C /opt/vagent/releases/<commit>`.
2. If `migrations/` changed, follow **Migration** first.
3. `deploy/release.sh /opt/vagent/releases/<commit>`. Before it touches the running service it checks that this release
   starts with these settings and this schema; a bad setting or a missing migration stops it there with nothing changed. Then it
   switches, waits for ready, and goes back by itself if the start fails. Exit 0 means the new release serves.
4. Open the site, send one typed question that needs a tool, and one spoken question if voice is on.

### Change a setting
A value the service refuses stops its next start, and nothing goes back by itself. So check a copy first:
1. `cp -p /etc/vagent/vagent.env /etc/vagent/vagent.env.new` and edit the copy.
2. Check it as the service will read it; it must print `preflight: ok`. If not, the service has not been touched:
   ```bash
   cd /opt/vagent/current
   systemd-run --wait --pipe --collect -p User=vagent -p Group=vagent -p WorkingDirectory="$(pwd -P)" \
     -p EnvironmentFile=/etc/vagent/vagent.env.new "$(pwd -P)/.venv/bin/python" -m vagent.preflight
   ```
3. Keep the old file until the service is ready, then delete it (it holds keys): `cp -p /etc/vagent/vagent.env /etc/vagent/vagent.env.old`,
   `mv /etc/vagent/vagent.env.new /etc/vagent/vagent.env`, `systemctl restart vagent`, and wait for `/health/ready`.

**It stays down after a bad value:** put the old file back, then `systemctl reset-failed vagent` and `systemctl start vagent`.
After 3 starts in 10 minutes systemd refuses any start until it is reset.
**"lease_ttl_s must exceed the slowest turn":** a longer model timeout or a fallback model makes the slowest turn longer. The message
gives the seconds; set `VAGENT_SESSIONS__LEASE_TTL_S` above them.

### Rollback
A release that starts but misbehaves: `deploy/release.sh /opt/vagent/releases/<previous>`. Keep the sites file of each
release and put the older one back with it: a field an older release does not know stops its start.
A release before P12 ignores `VAGENT_SITES__ONLY` and the per-site limits without a warning: a deployment dedicated to
one client then serves the packaged demo sites again. Roll forward instead where that matters.
**Leave the database at the newer schema.** A release from P12 on starts on a newer one. Releases before P12 want exactly
their own, and `alembic downgrade` deletes data (below 0009: every return request): take a dump first and
prefer rolling forward.

### Backup
`vagent-db-backup.timer` writes a dump a day to `/var/backups/vagent-db` and keeps 7. By hand:
`systemctl start vagent-db-backup && ls -l /var/backups/vagent-db`. **The dumps are on the same machine**: copy
them, encrypted, to another one, or a lost disk loses both. The settings file, the sites file and the commerce
credential files are not in a dump; keep a protected copy of them too.

### Restore
On a new machine first create the two roles and run `deploy/postgres-setup.sql` (its header says how); `pg_restore` fails without them.
1. `systemctl stop vagent vagent-catalog.timer vagent-prune.timer`.
2. Restore into a **new** database and look at it before anything is replaced:
   `sudo -u postgres createdb -O vagent_migrate vagent_restored` then
   `sudo -u postgres pg_restore --exit-on-error -d vagent_restored <dump>`.
3. Check the counts (`sessions`, `visitors`, `catalog_products`) and `alembic_version`.
4. Run `deploy/postgres-setup.sql` in the restored database too: a new one lets every role connect. Then swap: `ALTER DATABASE vagent RENAME TO vagent_broken; ALTER DATABASE vagent_restored RENAME TO vagent;`.
5. Start the service and the timers; run `vagent-catalog full` (the shop has moved on since the dump).
Drilled with 200,000 messages (96 MB): 8.7 s from total loss to ready with the commands at hand, restoring in place; the steps above were checked but not timed. What visitors did after the dump is lost, up to a day. A cart change or a return request that already reached the shop stays in the shop.
A restore also **brings back visitors who deleted their data after the dump**: repeat the deletions you know of.

### Migration
1. Dump first: `sudo -u postgres pg_dump -Fc -f /var/backups/vagent-db/pre-<commit>.dump vagent`.
2. From the new release's folder, as the OS user that may log in as `vagent_migrate`:
   `VAGENT_DATABASE__URL=postgresql+psycopg://vagent_migrate@/vagent?host=/run/postgresql .venv/bin/alembic upgrade head`.
3. Then deploy. A migration only adds, so the old release keeps serving while it runs.

### Rotate provider keys
1. Make the new key at the provider; keep the old one until step 3.
2. Replace it in the settings file (or the commerce site's credential file) and restart.
3. Check `/health/ready`, one typed and one spoken question, then revoke the old key at the provider.
`VAGENT_IDENTITY__TOKEN_SECRET` is different: changing it makes every visitor a new one. Do it only when it leaked.

## A provider is down
In each case visitors are told, nothing is invented, and no effect is repeated.

### LLM outage
**See:** `turn failed` or `model failed, its backup answers` with an `error_kind`; `degraded: model:cheap`.
**Happens by itself:** with `VAGENT_FALLBACK_MODEL__*` set (only a model that passed the evaluation), the turn starts over on the second model if nothing was shown
and nothing written; for 30 s later turns go straight to it. Without one, the visitor sees "try again".
**Do:** check the provider's status page. Expected to last: put an approved model of another provider in `VAGENT_MODEL__*` and restart.
`unauthorized` is a key problem, not an outage: rotate the key.

### Provider quota exhausted
**See:** `error_kind=rate_limited`. **Do:** look at `vagent-usage --by model --days 1`. A spike from one site: see **High
cost**. Real traffic: raise the plan, or lower `VAGENT_LIMITS__TURNS_PER_MINUTE_PER_SITE` below what the plan carries, so
that visitors are told to wait instead of failing. A free key carries about one live voice session.

### STT outage
Cascade lane only. **See:** `cascade provider error`, `voice lane failed lane=cascade`. The call ends and the widget asks the
visitor to type; for a minute new calls start on the site's `fallback_lane` if it has one.
**Do:** nothing for a short one. Long: set the site's `lane` to `native`, or turn voice off, and restart.

### TTS outage
Cascade lane only. **See:** `cascade speech failed`. The answer still appears as text in the widget.
**Do:** as for STT.

### Voice failure
Native lane. **See:** `voice provider error`, sessions ending with `provider_error`. A dropped connection resumes by itself a few
times; then the call ends and the widget asks the visitor to type.
**Do:** check the provider's status and quota. `audio_flood` endings with several calls open mean an overloaded process, not
visitors: see **Capacity overload**. Off: `VAGENT_VOICE__ENABLED=false` and restart; typing is not affected.

### LiveKit issue
**See:** `degraded: livekit`; calls that never reach "listening"; `livekit room failed`.
**Do:** restart the LiveKit server and check its ports (signalling over TLS, media over UDP, TCP as a fallback). If only some
networks fail, media is blocked: check the TCP and relay path. To go without it, remove `VAGENT_LIVEKIT__*` and restart: the
widget uses the voice socket.

## The shop

### WooCommerce timeout
**See:** `live terms unavailable`, results marked `unavailable` or `shop_unavailable`. The agent says it cannot check the price now; it
does not use an old one as current. **Do:** open the shop and time one REST call from this machine. A confirm click that timed out
is settled against the shop before it is tried again: do not repeat it by hand before looking at the cart or the order.

### Woo webhook failure
**See:** changes take up to five minutes instead of seconds; `webhook refused` (bad signature) or nothing at all.
The store disables a webhook after five failed deliveries, which a restart of this service can cause.
**Do:** in the store's admin, Settings > Advanced > Webhooks: set it back to Active. `webhook refused`: the secrets differ;
put the same one in both places. The poll keeps the catalog right meanwhile.

### Catalog sync failure
**See:** `systemctl --failed` lists `vagent-catalog`; `journalctl -u vagent-catalog`. Answers keep using the last good catalog, and
prices are still checked live. **Do:** fix the named cause (store down, credentials, database), then
`systemctl start vagent-catalog`. Doubtful catalog: run `vagent-catalog full --site <site>`.

## The machine

### PostgreSQL issue
**See:** `/health/ready` 503 with `database`; `state unavailable`; `turn lease not released`. Visitors get "try again"; nothing is answered from
memory. **Do:** `systemctl status postgresql`, disk space, then `SELECT state, count(*) FROM pg_stat_activity GROUP BY 1`. Restarting
PostgreSQL is safe: the service reconnects by itself and frees the conversations it held within seconds. Return requests that were being sent are settled against the shop at the next recovery pass.

### Capacity overload
**See:** `turn limited` with `busy`; 503 on voice tickets; slow answers; CPU of one process above one core.
**Do:** 1. `vagent-usage --by site --days 1`: one site or address? Lower its limit. 2. Real load: turn voice off first (one call
costs as much CPU as many typing visitors). 3. Lower `VAGENT_LIMITS__MAX_CONCURRENT_TURNS` so that those who get in are served. Do not
raise `VAGENT_VOICE__MAX_CONNECTIONS` while calls go over LiveKit, or add uvicorn workers: voice needs one process. Grow by moving a site to its own
deployment. Voice refused on mobile networks only: visitors there share addresses, so raise `VAGENT_VOICE__MAX_CONNECTIONS_PER_IP` to 2.

### High-cost incident
**See:** `vagent-usage --by site --days 1`, then `--by session`. **Do:** stop it first: lower
`VAGENT_LIMITS__DAILY_TURN_CAP_PER_SITE` and `VAGENT_VOICE__SITE_DAILY_S`, or turn voice off; restart. Then find the cause: one long
voice session (cost grows with its length: lower `max_session_s`), one address, or a model change. Compare with the
provider's own bill: the report is list price times reported tokens.

### Suspected tenant or security incident
1. **Contain.** Data of one site seen on another, or a leaked secret: stop the service (`systemctl stop vagent`). A site under
   attack only: remove it from the sites file and restart.
2. **Keep the evidence** before changing anything: copy the turn ledger, `journalctl -u vagent -o json` and a database dump to a
   folder only root reads.
3. **Rotate** what may have leaked: provider keys, commerce credentials, webhook secrets; the token secret if tokens may have
   been forged (every visitor starts anew).
4. **Find the reach:** by `request_id`, `session_id` and `site_id` in the ledger; effects in `cart_effect` records and the shop.
5. Fix with a test that fails without the fix, release, then tell the people whose data it was.
