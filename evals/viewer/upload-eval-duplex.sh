#!/usr/bin/env bash
set -uo pipefail

fixture=$(cd "$(dirname "$0")" && pwd)/eval-duplex.ifc
base=${EVAL_TILETOPIA_URL:?EVAL_TILETOPIA_URL is the tiletopia origin the eval stack uses}
token=${EVAL_TOKEN:?EVAL_TOKEN is the JWT the eval runs with}
wait_seconds=600

answer=$(mktemp)
trap 'rm -f "$answer"' EXIT

upload_fixture() {
  local status_code asset_id job_id job_status=queued
  status_code=$(curl -sS -o "$answer" -w '%{http_code}' -H "Authorization: Bearer $token" \
    -F "file=@$fixture;filename=eval-duplex.ifc" "$base/api/v1/assets")
  if [ "$status_code" != 201 ]; then
    echo "upload answered $status_code: $(head -c 300 "$answer")" >&2
    return 1
  fi
  asset_id=$(jq -er .id "$answer")
  job_id=$(jq -er .job_id "$answer")
  for _ in $(seq "$wait_seconds"); do
    job_status=$(curl -fsS -H "Authorization: Bearer $token" "$base/api/v1/jobs/$job_id" | jq -r .status)
    if [ "$job_status" != queued ] && [ "$job_status" != running ]; then
      break
    fi
    sleep 1
  done
  if [ "$job_status" != done ]; then
    echo "job $job_id ended $job_status" >&2
    return 1
  fi
  echo "$asset_id"
}

listing=$(curl -fsS -G -H "Authorization: Bearer $token" --data-urlencode 'q=eval-duplex.ifc' \
  --data-urlencode 'status=ready' "$base/api/v1/assets") || exit 1
asset_id=$(jq -r '[.[] | select(.name == "eval-duplex.ifc")][0].id // empty' <<<"$listing")
if [ -z "$asset_id" ]; then
  asset_id=$(upload_fixture) || exit 1
fi

door_count=$(curl -fsS -G -H "Authorization: Bearer $token" \
  --data-urlencode 'filter={"@classFullName":"IfcDoor"}' --data-urlencode 'top=1' \
  "$base/v1/assets/$asset_id/elements" | jq -r .total)
if [ "$door_count" != 6 ]; then
  echo "asset $asset_id has $door_count doors, the fixture has 6" >&2
  exit 1
fi
echo "$asset_id"
