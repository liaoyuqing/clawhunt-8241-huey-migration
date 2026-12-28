#!/bin/bash
# Starts the in-image PostgreSQL 16 cluster when MEMBERHUB_INTERNAL_PG=1 (Harbor single-container mode).
set -e
if [ "${MEMBERHUB_INTERNAL_PG:-1}" = "1" ]; then
  if [ ! -s /etc/postgresql/16/main/postgresql.conf ]; then
    pg_createcluster 16 main
  fi
  sed -ri 's/(peer|scram-sha-256|md5|ident)/trust/g' /etc/postgresql/16/main/pg_hba.conf
  pg_ctlcluster 16 main start || true
  for i in $(seq 1 30); do
    if su postgres -c 'pg_isready -q'; then break; fi
    sleep 1
  done
  su postgres -c "psql -tAc \"SELECT 1 FROM pg_roles WHERE rolname='memberhub'\"" | grep -q 1 || su postgres -c "psql -c \"CREATE ROLE memberhub LOGIN SUPERUSER\""
  su postgres -c "psql -tAc \"SELECT 1 FROM pg_database WHERE datname='memberhub'\"" | grep -q 1 || su postgres -c "createdb -O memberhub memberhub"
fi
exec "$@"
