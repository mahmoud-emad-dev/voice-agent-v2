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

## Secrets
Never committed. Configuration is read from the environment (`.env` files are git-ignored).
