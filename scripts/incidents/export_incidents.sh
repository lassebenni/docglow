#!/usr/bin/env bash
# Write the incidents JSON for `docglow generate --incidents-file`. Needs DBT_PASSWORD_PRD in the environment
# (vt-dbt: `eval "$(just db-export-env)"`). Usage: export_incidents.sh [out.json]
set -euo pipefail
OUT="${1:-incidents.json}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PGAPPNAME="${PGAPPNAME:-docglow-incidents}" PGPASSWORD="$DBT_PASSWORD_PRD" \
  psql -h "${PGHOST:-vm-vt-dp-pg-prd.westeurope.cloudapp.azure.com}" -U "${PGUSER:-dbt}" -d "${PGDATABASE:-vantilburg_dwh}" \
  -v ON_ERROR_STOP=1 -At -f "$HERE/incidents.sql" > "$OUT"
python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print(f\"{sum(len(v) for v in d['tests'].values())} incidents on {len(d['tests'])} tests; {d['dropped_stale']} stale dropped\")" "$OUT"
