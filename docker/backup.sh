#!/bin/sh
# Every day: a database dump kept here for 14 days, then it and the files go off the server.
# `once` makes one now and exits. The vault keys are never in here: a dump alone opens no token.
set -u
run() {
  day=$(date -u +%Y%m%dT%H%M%SZ)
  pg_dump -Fc -f /backups/part platform && pg_restore -l /backups/part >/dev/null &&
    mv /backups/part "/backups/$day.dump" &&
    rclone copy "/backups/$day.dump" "$BACKUP_TO/db" &&
    rclone sync /files "$BACKUP_TO/files" --backup-dir "$BACKUP_TO/files-removed/$day" || return 1
  find /backups -name '*.dump' -mtime +14 -delete
  echo "backup $day done"
  # An outside monitor that hears nothing for a day emails you.
  [ -z "${BACKUP_PING_URL:-}" ] || wget -q -O /dev/null "$BACKUP_PING_URL" || true
}
[ "${1:-}" = once ] && { run; exit; }
while true; do
  if run; then sleep 86400; else echo "BACKUP FAILED, trying again in an hour" >&2; sleep 3600; fi
done
