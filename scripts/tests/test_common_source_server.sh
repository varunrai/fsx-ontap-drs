#!/usr/bin/env bash
# source_server_id (#318): one live source server per short hostname, or a clear failure. Two live servers with the
# same short name (other domains, or one added after onboarding) are narrowed by the instance id, never guessed.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"
# Stub aws: describe-source-servers answers the JSON in $SERVERS_FILE.
cat >"$T/bin/aws" <<'STUB'
#!/usr/bin/env bash
[[ "$1 $2" == "drs describe-source-servers" ]] && { cat "$SERVERS_FILE"; exit 0; }
exit 1
STUB
chmod +x "$T/bin/aws"
fail=0
server() { # server <id> <hostname> <instance> [state]
  jq -cn --arg id "$1" --arg h "$2" --arg i "$3" --arg st "${4:-CONTINUOUS}" \
    '{sourceServerID: $id, sourceProperties: {identificationHints: {hostname: $h, awsInstanceID: $i}},
      dataReplicationInfo: {dataReplicationState: $st}}'
}
servers() { jq -s '{items: .}' >"$T/servers.json"; }
call() { # call <args...> -> $OUT, $RC
  OUT="$(env -i PATH="$T/bin:${TEST_PATH:-/usr/bin:/bin}" REGION=us-east-1 TF_DIR="$T/none" SERVERS_FILE="$T/servers.json" \
    bash -c ". '$ROOT/scripts/common.sh'; source_server_id \"\$@\"" _ "$@" 2>&1)"
  RC=$?
}
check() { if eval "$2"; then echo "PASS $1"; else echo "FAIL $1 (rc=$RC): $OUT"; fail=1; fi; }

{ server s-0aaaaaaaaaaaaaaaa app01.dev.example.com i-0aaaaaaaaaaaaaaaa; } | servers
call APP01
check "one match by short name" '[[ $RC -eq 0 && "$OUT" == s-0aaaaaaaaaaaaaaaa ]]'
call app01.dev.example.com
check "an FQDN is matched by its short name" '[[ $RC -eq 0 && "$OUT" == s-0aaaaaaaaaaaaaaaa ]]'

{ server s-0aaaaaaaaaaaaaaaa app01.dev.example.com i-0aaaaaaaaaaaaaaaa
  server s-0bbbbbbbbbbbbbbbb app01.prod.example.com i-0bbbbbbbbbbbbbbbb; } | servers
call APP01
check "two live matches and no instance: fails and lists both" \
  '[[ $RC -ne 0 ]] && grep -q "2 live DRS source servers" <<<"$OUT" && grep -q s-0aaaaaaaaaaaaaaaa <<<"$OUT" && grep -q s-0bbbbbbbbbbbbbbbb <<<"$OUT"'
call APP01 i-0bbbbbbbbbbbbbbbb
check "two live matches: the instance id picks one" '[[ $RC -eq 0 && "$OUT" == s-0bbbbbbbbbbbbbbbb ]]'
call APP01 i-0cccccccccccccccc
check "two live matches, an instance id matching neither: no server" '[[ $RC -eq 0 && -z "$OUT" ]]'

{ server s-0aaaaaaaaaaaaaaaa app01.dev.example.com i-0aaaaaaaaaaaaaaaa DISCONNECTED
  server s-0bbbbbbbbbbbbbbbb app01.prod.example.com i-0bbbbbbbbbbbbbbbb; } | servers
call APP01
check "a disconnected server does not count" '[[ $RC -eq 0 && "$OUT" == s-0bbbbbbbbbbbbbbbb ]]'
exit $fail
