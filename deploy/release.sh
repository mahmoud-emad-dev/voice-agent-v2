#!/usr/bin/env bash
# Switch a machine to one release and prove it, or roll back. Run as root on the machine
# that runs the service, after the release is unpacked in its own folder:
#   deploy/release.sh <release-dir> [--drill-fail]
# Installs it (install.sh) and runs its preflight (settings, site files, schema) while the
# running service is untouched: a release that cannot start with these settings or this
# database stops there, exit 1. Then installs the systemd units, points `current` at it,
# restarts the service and waits for /health/ready. A start that crashes or fails is a failed
# release at once (no waiting out the whole window): `current` goes back to the previous
# release, which must be ready again. --drill-fail makes this start fail on purpose, to
# time the rollback. Exit 0 only when the new release is serving.
set -euo pipefail
release="$(cd "${1:?usage: release.sh <release-dir> [--drill-fail]}" && pwd)"
drill="${2:-}"
home="${VAGENT_HOME:-/opt/vagent}"
etc="${VAGENT_ETC:-/etc/vagent}"
units="${SYSTEMD_UNIT_DIR:-/etc/systemd/system}"
backups="${VAGENT_BACKUP_DIR:-/var/backups/vagent-db}"
port="${UVICORN_PORT:-8000}"
wait_s="${READY_WAIT_S:-600}"   # a cold index build at a free-tier pace plus rate-limit waits
service=vagent

ready() { curl -fsS "http://127.0.0.1:$port/health/ready" >/dev/null 2>&1; }
show() { systemctl show "$service" -p "$1" --value; }
log() { echo "release: $*"; }

"$release/deploy/install.sh" "$release"
# As the service will run: its user, its folder, its settings file read by systemd itself.
# Rolling back would not help here: the previous release reads the same settings file.
if ! systemd-run --quiet --wait --pipe --collect -p User=vagent -p Group=vagent \
    -p WorkingDirectory="$release" -p EnvironmentFile="$etc/vagent.env" \
    "$release/.venv/bin/python" -m vagent.preflight; then
  log "preflight failed: nothing was changed, the running release keeps serving"; exit 1
fi
for unit in vagent.service vagent-prune.service vagent-prune.timer \
            vagent-db-backup.service vagent-db-backup.timer \
            vagent-catalog.service vagent-catalog.timer; do
  install -m 0644 "$release/deploy/$unit" "$units/$unit"
done
previous="$(readlink "$home/current" || true)"
ln -sfn "$release" "$home/current"
if [[ $drill == --drill-fail ]]; then
  # A second EnvironmentFile is read after the settings file, so its value wins (an
  # Environment= line would lose to the EnvironmentFile). The folder does not exist.
  printf 'VAGENT_HTTP__SITE_DIR=/nonexistent-drill\n' > "$etc/drill.env"
  mkdir -p "$units/$service.service.d"
  printf '[Service]\nEnvironmentFile=%s/drill.env\n' "$etc" > "$units/$service.service.d/drill.conf"
fi
# The dump folder must exist before the backup unit starts: its sandbox (ReadWritePaths)
# is set up before any command of the unit runs.
install -d -m 0700 "$backups"
chown postgres:postgres "$backups"
systemctl daemon-reload
systemctl enable --now vagent-prune.timer vagent-db-backup.timer vagent-catalog.timer
systemctl reset-failed "$service" 2>/dev/null || true   # the unit stops after 3 failed starts
systemctl enable "$service"
systemctl restart "$service"
restarts="$(show NRestarts)"

started=$SECONDS ok=
while (( SECONDS - started < wait_s )); do
  if ready; then ok=1; break; fi
  # Result turns to exit-code as soon as the process dies, before systemd's restart delay.
  if (( $(show NRestarts) > restarts )) || [[ $(show Result) != success ]] ||
     [[ ! $(show ActiveState) =~ ^(active|activating)$ ]]; then
    log "start failed: result $(show Result), state $(show ActiveState)"; break
  fi
  sleep 2
done
rm -f "$etc/drill.env" "$units/$service.service.d/drill.conf"
if [[ -n $ok ]]; then log "ok: $release ready in $((SECONDS - started)) s"; exit 0; fi

if [[ -z $previous ]]; then log "failed: no previous release to return to"; exit 1; fi
seen=$SECONDS
ln -sfn "$previous" "$home/current"
systemctl daemon-reload
systemctl reset-failed "$service" 2>/dev/null || true
systemctl restart "$service"
while (( SECONDS - seen < wait_s )); do
  if ready; then log "rolled back to $previous: ready $((SECONDS - seen)) s after the failure"; exit 1; fi
  sleep 2
done
log "failed: the previous release is not ready either"
exit 2
