#!/bin/sh
# First start only. Migrations grant privileges to these roles.
set -e
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
  -v app="$APP_DB_PASSWORD" -v relay="$RELAY_DB_PASSWORD" \
  -v watchdog="$WATCHDOG_DB_PASSWORD" \
  -v console="$CONSOLE_DB_PASSWORD" <<'SQL'
CREATE ROLE platform_app LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'app';
CREATE ROLE platform_relay LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'relay';
CREATE ROLE platform_watchdog LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'watchdog';
CREATE ROLE platform_console LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'console';
SQL
