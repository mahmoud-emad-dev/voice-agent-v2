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

## Secrets
Never committed. Configuration is read from the environment (`.env` files are git-ignored).
