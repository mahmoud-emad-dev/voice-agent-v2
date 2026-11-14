# Environments

## Lifecycle
```text
development -> staging -> production
```

- **development:** active engineering. Fast iteration and tests.
- **staging:** integration environment for realistic validation before production (external APIs, browser/voice integration, deployment checks, acceptance tests).
- **production:** public, stable release. Changes arrive only through the accepted promotion path.

Experiments and reference snapshots live outside this repo and are not part of the lifecycle.

## Branches
| Branch | Use |
|---|---|
| `main` | development: every phase is merged here after review |
| `phase/pNN-*` | one phase of work, branched from `main` |
| `staging` | release candidate (created when the first release is cut) |
| `v*` tags | production releases, tagged from `staging` |

Git is the source of truth for code. Server directories are deployments or workspaces, not history.

## Deploy path
A deployment runs one commit of `main`: exported (`git archive`) into its own release folder, installed from the lock (`deploy/install.sh`), switched in by a `current` link, restarted, and accepted only when `/health/ready` answers 200. A failed readiness check points the link back to the previous release. Settings come from a root-owned environment file per deployment (`deploy/vagent.env.example` lists the names). Staging and production run the same release; whatever differs between them (environment name, allowed origins, trusted proxy, tracing endpoint, host page, limits, visitor-text switch, keys) is in their settings files, never in code. The server operator runs the deploy; server-specific facts are not kept in this repo.

A deployment with a commerce site (P7) also has: migration 0004 applied before the service starts, the catalog sync timer (`deploy/vagent-catalog.timer`, every 5 minutes, its own small database pool), a server-local file of extra sites (the store's address, no secrets) and a folder of per-site credential files readable only by the service, and webhooks from the store to `/api/v1/webhooks/woocommerce/<site>`. A rollback to a release without the catalog sync disables its timer.

A deployment with voice (P8) also has: migration 0005 applied, `VAGENT_VOICE__ENABLED` and its key in the settings file, and a proxy that passes WebSocket upgrades on `/api/v1/voice/ws` (idle timeout above the voice session cap). Rolling back to a release before 0005 works only while no voice message is stored (its downgrade refuses otherwise; a session holding one cannot be read by the older release): after voice is used, roll forward. Code before P8 also refuses a sites file with `[<site>.voice]` profiles, so a code rollback goes with the sites file of that release (the extra sites file included). Turning voice off needs neither: set `VAGENT_VOICE__ENABLED=false`.

## Secrets
Never committed. Configuration is read from the environment (`.env` files are git-ignored).
