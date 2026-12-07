# Releases

The lifecycle is **development → staging → production**. A release is a single commit, exported into its own folder and switched in as one unit. Staging gets every release first. Production gets a tagged release after staging has passed its checks.

```bash
git archive <commit> | tar -x -C /opt/vagent/releases/<commit>
deploy/release.sh /opt/vagent/releases/<commit>   # install, switch, restart, wait for ready; else roll back
```

- `release.sh` installs the release with `uv sync --frozen --no-dev` and points `current` at it. It then restarts the service and waits for `/health/ready`, whose 503 names whatever is still loading. If the new release fails to start, `current` goes back to the previous release. `--drill-fail` makes a start fail on purpose, so a rollback can be timed.
- `deploy/` contains:
  - a sandboxed, non-root systemd unit that writes only to its state folder;
  - timers for pruning old turn records, refreshing the catalog and backing up the database;
  - the settings template;
  - the PostgreSQL setup, with separate migration and runtime roles and row-level security.
- Run one worker per service (`WEB_CONCURRENCY=1`). Live voice sessions are held in the process.
- The `Dockerfile` builds the same service as a container image.

Lifecycle and branches are covered in [ENVIRONMENTS.md](../ENVIRONMENTS.md); hosting notes and the operator's runbooks are in [RUNBOOKS.md](RUNBOOKS.md).
