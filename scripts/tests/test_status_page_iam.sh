#!/usr/bin/env bash
# Guard: the hosted status page Lambda role must stay read-only.
# Lints modules/orchestrator/status_page_iam.tf with an embedded python3 tokenizer (stdlib only): comments
# are stripped outside strings, then every `actions` attribute must be a literal list of plain double-quoted
# strings. A statement with a literal effect = "Deny" grants nothing, so its actions skip the grant checks. Also checked: action allow/deny lists, the managed-policy attachment, the IAM resource types used,
# and that no sibling .tf file attaches a policy to the status role. Anything the lint cannot read as a literal
# (jsonencode, heredocs, file(), non-literal or non-string list elements ...) fails, so it cannot hide an action.
# Resources (ARNs) are not inspected: Describe-style actions need "*".
# Every FAIL line carries a stable CODE (FAIL CODE: message); the self-test asserts the specific code.
# Usage: test_status_page_iam.sh [path-to-status_page_iam.tf]   (or env STATUS_IAM_FILE)
# With a path only that file is linted. Without one the real file is linted, then the self-test section proves
# each known evasion and bad action is rejected with its specific code.
HERE="$(cd "$(dirname "$0")" && pwd)"
REAL="$HERE/../../modules/orchestrator/status_page_iam.tf"
F="${1:-${STATUS_IAM_FILE:-}}"

read -r -d '' PYLINT <<'PYEOF'
import os, re, sys

class Err(Exception):
    pass

def read_string(src, i):
    """src[i] == '"'. Returns (raw content, index after the closing quote). Handles escapes and ${...}."""
    n, j, buf = len(src), i + 1, []
    while True:
        if j >= n or src[j] == "\n":
            raise Err("unterminated string")
        ch = src[j]
        if ch == "\\":
            buf.append(src[j:j + 2]); j += 2; continue
        if ch == '"':
            return "".join(buf), j + 1
        if src.startswith(("$${", "%%{"), j):  # HCL escapes for a literal ${ / %{: not an interpolation
            buf.append(src[j:j + 3]); j += 3; continue
        if src.startswith(("${", "%{"), j):
            depth, k = 1, j + 2
            while depth:
                if k >= n:
                    raise Err("unterminated interpolation")
                c = src[k]
                if c == '"':
                    _, k = read_string(src, k); continue
                depth += (c == "{") - (c == "}")
                k += 1
            buf.append(src[j:k]); j = k; continue
        buf.append(ch); j += 1

def tokenize(src):
    """Tokens: ('S', value) string, ('I', name) identifier, ('P', char) punctuation/other. Comments dropped."""
    toks, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c in " \t\r\n":
            i += 1
        elif c == "#" or src.startswith("//", i):
            j = src.find("\n", i); i = n if j < 0 else j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            if j < 0:
                raise Err("unterminated block comment")
            i = j + 2
        elif c == '"':
            v, i = read_string(src, i); toks.append(("S", v))
        elif c.isalpha() or c == "_":
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] in "_-"):
                j += 1
            toks.append(("I", src[i:j])); i = j
        else:
            toks.append(("P", c)); i += 1
    return toks

FORBIDDEN = ["jsonencode", "inline_policy", "managed_policy_arns", "Action", "NotAction", "not_actions",
             "file", "templatefile", "source_policy_documents", "override_policy_documents"]
ALLOWED = {"drs:DescribeSourceServers", "drs:DescribeRecoveryInstances", "drs:DescribeJobs",
           "ssm:GetParametersByPath", "ssm:DescribeAutomationExecutions", "ssm:GetAutomationExecution",
           "ec2:DescribeInstances", "ec2:DescribeVolumes", "ec2:DescribeSubnets", "fsx:DescribeFileSystems",
           "cloudwatch:GetMetricData", "secretsmanager:GetSecretValue",
           # #315: decrypt a read-only ONTAP secret on a customer managed key (only with secret_kms_key_arns set, and
           # only through Secrets Manager: kms:ViaService); it changes nothing
           "kms:Decrypt",
           # readiness checks (status page Onboarding & readiness view)
           "drs:GetLaunchConfiguration", "drs:GetReplicationConfiguration", "drs:ListLaunchActions", "ec2:DescribeLaunchTemplateVersions",
           # several file systems: orchestrator deployments are discovered by tag
           "tag:GetResources"}
RES_OK = {"aws_iam_role", "aws_iam_role_policy", "aws_iam_role_policy_attachment"}
ATTACH_TYPES = {"aws_iam_role_policy", "aws_iam_role_policy_attachment", "aws_iam_policy_attachment",
                "aws_iam_role_policies_exclusive", "aws_iam_role_policy_attachments_exclusive"}
VPC = "service-role/AWSLambdaVPCAccessExecutionRole"

rc = 0
def ok(msg):
    print("PASS " + msg)
def bad(code, msg):
    global rc
    rc = 1
    print("FAIL %s: %s" % (code, msg))

def is_deny(toks, k):
    """True when the block holding toks[k] has, at its own depth, exactly effect = "Deny"."""
    depth, i = 0, k - 1
    while i >= 0:
        if toks[i] == ("P", "}"):
            depth += 1
        elif toks[i] == ("P", "{"):
            if not depth:
                break
            depth -= 1
        i -= 1
    if i < 0:
        return False
    depth, m = 0, i + 1
    while m < len(toks) and depth >= 0:
        if toks[m] == ("P", "{"):
            depth += 1
        elif toks[m] == ("P", "}"):
            depth -= 1
        elif not depth and toks[m:m + 3] == [("I", "effect"), ("P", "="), ("S", "Deny")]:
            after = toks[m + 3] if m + 3 < len(toks) else None
            return after == ("P", "}") or (after is not None and after[0] == "I")
        m += 1
    return False

def lint(path):
    if not os.path.isfile(path):
        bad("MISSING", "status_page_iam.tf is missing (%s)" % path); return
    try:
        toks = tokenize(open(path, encoding="utf-8").read())
    except (Err, UnicodeDecodeError) as e:
        bad("UNPARSEABLE", str(e)); return

    # Constructs that can carry actions the literal extraction would not see.
    for k, (t, v) in enumerate(toks):
        if t == "I" and v in FORBIDDEN:
            bad("FORBIDDEN_" + v, "forbidden construct %s (actions must be literal lists)" % v)
        # quoted JSON key or a literal JSON policy string; an exact allowlisted action name such as
        # "drs:ListLaunchActions" is not policy JSON
        if t == "S" and "Action" in v and v not in ALLOWED:
            code = "NotAction" if "NotAction" in v else "Action"
            bad("FORBIDDEN_" + code, "string containing %s (literal policy JSON?): %r" % (code, v[:60]))
        if (t, v) == ("P", "<") and k + 1 < len(toks) and toks[k + 1] == ("P", "<"):
            bad("FORBIDDEN_heredoc", "heredoc (<<) is forbidden")

    # Every `actions =` must be a literal list holding only plain double-quoted strings.
    actions, found_attr = [], False
    for k, tok in enumerate(toks):
        if tok != ("I", "actions") or k + 1 >= len(toks) or toks[k + 1] != ("P", "="):
            continue
        found_attr = True
        if k + 2 >= len(toks) or toks[k + 2] != ("P", "["):
            bad("NONLITERAL_ACTIONS", "actions is not a literal list"); continue
        j, want_item, good, denied = k + 3, True, True, is_deny(toks, k)
        while True:
            if j >= len(toks):
                bad("LIST_ELEMENT", "unterminated actions list"); good = False; break
            t, v = toks[j]
            if (t, v) == ("P", "]"):
                break
            if want_item and t == "S":
                if "${" in v or "%{" in v:
                    bad("INTERP_ACTION", "interpolation in action string %r" % v); good = False
                if not denied:
                    actions.append(v)
                want_item = False
            elif not want_item and (t, v) == ("P", ","):
                want_item = True
            else:
                bad("LIST_ELEMENT", "non-string or malformed element %r in actions list" % (v,)); good = False; break
            j += 1
        if good:
            ok("actions list at token %d is literal strings only" % k)
    if not found_attr or not actions:
        bad("NO_ACTIONS", "no literal actions found")
    else:
        ok("found %d action strings" % len(actions))

    def deny(code, label, rx):
        hits = [a for a in actions if re.search(rx, a)]
        bad(code, "%s: %s" % (label, " ".join(hits))) if hits else ok("no " + label)
    deny("WILDCARD", "wildcard action", r"\*")
    deny("LAMBDA_INVOKE", "lambda:Invoke action", r"^lambda:Invoke")
    deny("IAM_ACTION", "iam: action", r"^iam:")
    deny("STS_ACTION", "sts: action", r"^sts:")
    deny("MUTATING", "write/mutating action", r":(Put|Create|Delete|Modify|Update|Start|Stop|Terminate|Send|Attach)")
    extra = [a for a in actions if a not in ALLOWED]
    bad("NOT_ALLOWLISTED", "actions outside the read-only allowlist: " + " ".join(extra)) if extra \
        else ok("every action is on the read-only allowlist")

    # Managed policies: only the VPC access execution role.
    arns = []
    for k, tok in enumerate(toks):
        if tok == ("I", "policy_arn") and k + 2 < len(toks) and toks[k + 1] == ("P", "="):
            arns.append(toks[k + 2][1] if toks[k + 2][0] == "S" else None)
    others = [a for a in arns if a is None or not a.endswith(VPC)]
    bad("OTHER_MANAGED_POLICY", "unexpected managed policy %r" % others) if others else ok("no other managed policy")
    has_attach = any(toks[k] == ("I", "resource") and toks[k + 1] == ("S", "aws_iam_role_policy_attachment")
                     for k in range(len(toks) - 1))
    vpc_ok = has_attach and any(a and a.endswith(VPC) for a in arns)
    ok("AWSLambdaVPCAccessExecutionRole attached") if vpc_ok else bad("VPC_ATTACH_MISSING", "AWSLambdaVPCAccessExecutionRole attachment missing")

    # Every `policy =` of an IAM policy resource must be exactly data.aws_iam_policy_document.<name>[<idx>].json.
    k = 0
    while k < len(toks) - 3:
        if toks[k] == ("I", "resource") and toks[k + 1] in (("S", "aws_iam_role_policy"), ("S", "aws_iam_policy")) \
                and toks[k + 3] == ("P", "{"):
            depth, m, seen = 1, k + 4, False
            while m < len(toks) and depth:
                if toks[m] == ("P", "{"):
                    depth += 1
                elif toks[m] == ("P", "}"):
                    depth -= 1
                elif toks[m] == ("I", "policy") and m + 1 < len(toks) and toks[m + 1] == ("P", "="):
                    seen = True
                    ref = toks[m + 2:m + 7]
                    n = m + 7
                    good = len(ref) == 5 and ref[:3] == [("I", "data"), ("P", "."), ("I", "aws_iam_policy_document")] \
                        and ref[3] == ("P", ".") and ref[4][0] == "I"
                    if good and toks[n:n + 1] == [("P", "[")]:  # optional [index]
                        while n < len(toks) and toks[n] != ("P", "]"):
                            n += 1
                        n += 1
                    good = good and toks[n:n + 2] == [("P", "."), ("I", "json")] and \
                        (n + 2 >= len(toks) or toks[n + 2][0] == "I" or toks[n + 2] == ("P", "}"))
                    if not good:
                        bad("POLICY_NOT_DATA_JSON", "policy of %s is not data.aws_iam_policy_document.<name>.json" % toks[k + 2][1])
                m += 1
            if not seen:
                bad("POLICY_NOT_DATA_JSON", "%s has no policy attribute" % toks[k + 2][1])
            k = m
        else:
            k += 1
    if rc == 0:
        ok("every IAM policy comes from an aws_iam_policy_document")

    # IAM resource types used.
    res = sorted({toks[k + 1][1] for k in range(len(toks) - 1)
                  if toks[k] == ("I", "resource") and toks[k + 1][0] == "S" and toks[k + 1][1].startswith("aws_iam_")})
    badres = [r for r in res if r not in RES_OK]
    bad("IAM_RESOURCE_TYPE", "unexpected IAM resource types: " + " ".join(badres)) if badres else ok("only allowed aws_iam_* resource types")
    dat = sorted({toks[k + 1][1] for k in range(len(toks) - 1)
                  if toks[k] == ("I", "data") and toks[k + 1][0] == "S" and toks[k + 1][1].startswith("aws_iam_")})
    baddat = [d for d in dat if d != "aws_iam_policy_document"]
    bad("IAM_DATA_SOURCE", "unexpected IAM data sources: " + " ".join(baddat)) if baddat else ok("only aws_iam_policy_document data sources")

    # No other .tf file in the module may attach a policy to the status role (by reference or by name string).
    d, me = os.path.dirname(os.path.abspath(path)), os.path.basename(path)
    for name in sorted(os.listdir(d)):
        if not name.endswith(".tf") or name == me:
            continue
        cur = ""
        for line in open(os.path.join(d, name), encoding="utf-8", errors="replace"):
            m = re.match(r'resource\s+"([^"]+)"', line)
            if m:
                cur = m.group(1)
            elif line.startswith("}"):
                cur = ""
            if cur in ATTACH_TYPES and (re.search(r"aws_iam_role\.status\b", line) or re.search(r'[-_]status["}]', line)):
                bad("SIBLING_ATTACH", "%s attaches a policy to the status role" % name); break
    if rc == 0:
        print("PASS status page IAM is read-only")

lint(sys.argv[1])
sys.exit(rc)
PYEOF

lint() { python3 -I -c "$PYLINT" "$1"; }

if [ -n "$F" ]; then
  lint "$F"; exit $?
fi

lint "$REAL"; fail=$?
# The readiness checks read the DRS launch and replication settings and the EC2 launch template (read-only actions).
for a in drs:GetLaunchConfiguration drs:GetReplicationConfiguration drs:ListLaunchActions ec2:DescribeLaunchTemplateVersions; do
  if grep -q "\"$a\"" "$REAL"; then echo "PASS readiness action $a granted"; else echo "FAIL MISSING_READINESS: $a not granted"; fail=1; fi
done

# Several file systems: statement-level checks the action lint cannot express.
stmt_check() { # file : prints FAIL lines, returns 1 on any
  python3 -I - "$1" <<'PYEOF'
import re, sys
src = open(sys.argv[1], encoding="utf-8").read()
src = re.sub(r"^\s*#.*$", "", src, flags=re.M)
def stmt(sid):
    m = re.search(r'statement\s*\{[^{}]*?sid\s*=\s*"%s"(.*?)\n  \}' % re.escape(sid), src, re.S)
    return m.group(1) if m else None
rc = 0
tag = stmt("TagDiscovery")
if tag is None or re.findall(r'"([^"]+)"', re.search(r"actions\s*=\s*\[(.*?)\]", tag, re.S).group(1)) != ["tag:GetResources"]:
    print("FAIL TAG_STATEMENT: TagDiscovery must exist and contain only tag:GetResources"); rc = 1
else:
    print("PASS TagDiscovery holds only tag:GetResources")
sec = stmt("StatusOntapSecret")
res = re.search(r"resources\s*=\s*(.*)", sec or "")
# #125: the own secrets are local.status_ontap_secret_arns, whose definition is pinned to the file systems' read-only
# secrets (status_ontap_secret_arn), so neither can widen to an admin secret or a wildcard
own = re.search(r"^\s*status_ontap_secret_arns\s*=\s*(.*)$", src, re.M)
if not res or re.sub(r"\s", "", res.group(1)) != "concat(local.status_ontap_secret_arns,var.status_discovery_secret_arns)":
    print("FAIL SECRET_RESOURCES: secrets statement must be own secrets plus var.status_discovery_secret_arns"); rc = 1
elif not own or re.sub(r"\s", "", own.group(1)) != "distinct([forkinlocal.backend_keys:local.backends[k].status_ontap_secret_arn])":
    print("FAIL SECRET_RESOURCES: local.status_ontap_secret_arns must be the file systems' status_ontap_secret_arn"); rc = 1
else:
    print("PASS secrets statement is the own secret plus the listed discovery secrets")
sys.exit(rc)
PYEOF
}
stmt_check "$REAL" || fail=1

# ------------------------------------------------------------------ self-test
# The unmodified copy must pass (also with comments that contain ] " and // in them); every mutation below must
# be rejected with its SPECIFIC code, so removing any single check turns this section red.
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/control"
cp "$REAL" "$T/control/status_page_iam.tf"
lint "$T/control/status_page_iam.tf" >/dev/null && echo "PASS selftest: unmodified copy accepted" || { echo "FAIL selftest: unmodified copy rejected"; fail=1; }

accept() { # name sed-expr : lint must pass
  mkdir -p "$T/$1"; sed "$2" "$REAL" > "$T/$1/status_page_iam.tf"
  if lint "$T/$1/status_page_iam.tf" >/dev/null; then echo "PASS selftest: $1 accepted"; else echo "FAIL selftest: $1 wrongly rejected"; fail=1; fi
}
reject() { # name code  (file already at $T/<name>/status_page_iam.tf)
  local out; out="$(lint "$T/$1/status_page_iam.tf")"; local rc=$?
  if [ "$rc" -ne 0 ] && printf '%s\n' "$out" | grep -q "^FAIL $2:"; then echo "PASS selftest: $1 rejected ($2)"
  else echo "FAIL selftest: $1 not rejected with $2"; fail=1; fi
}
mutant() { # name code append-text [sed-expr]
  mkdir -p "$T/$1"
  if [ -n "${4:-}" ]; then sed "$4" "$REAL" > "$T/$1/status_page_iam.tf"; else cp "$REAL" "$T/$1/status_page_iam.tf"; fi
  [ -n "$3" ] && printf '\n%s\n' "$3" >> "$T/$1/status_page_iam.tf"
  reject "$1" "$2"
}
A='"fsx:DescribeFileSystems"'
inj() { echo "s/$A/$A, $1/"; }  # add one more literal action next to the fsx one
doc() { printf 'data "aws_iam_policy_document" "y" {\n  statement {\n    actions   = %s\n    resources = ["*"]\n  }\n}\n' "$1"; }

accept "literal dollar-escape string" 's|sid       = "DrsRead"|sid       = "$${literal}" # "|'
accept "literal percent-escape string" 's|sid       = "DrsRead"|sid       = "%%{literal}" # "|'
accept "trailing comments with brackets and quotes" 's|'"$A"',|'"$A"', # see [1] "ec2:RunInstances" // x /* y|'
# A Deny statement grants nothing; anything but a literal effect = "Deny" in the same block is read as a grant.
stmt() { # effect-line : a policy document with one mutating action
  printf 'data "aws_iam_policy_document" "y" {\n  statement {\n    %s\n    actions   = ["logs:CreateLogGroup"]\n    resources = ["*"]\n  }\n}\n' "$1"
}
mkdir -p "$T/deny"; cp "$REAL" "$T/deny/status_page_iam.tf"; stmt 'effect    = "Deny"' >> "$T/deny/status_page_iam.tf"
lint "$T/deny/status_page_iam.tf" >/dev/null && echo "PASS selftest: deny statement accepted" || { echo "FAIL selftest: deny statement rejected"; fail=1; }
mutant "allow of a mutating action"   MUTATING "$(stmt 'effect    = "Allow"')"
mutant "effect from a variable"       MUTATING "$(stmt 'effect    = var.effect')"
mutant "conditional effect"           MUTATING "$(stmt 'effect    = "Deny" == var.x ? "Deny" : "Allow"')"
mutant "deny only in a nested block"  MUTATING "$(stmt 'condition { effect = "Deny" }')"
mutant "deny in another statement"    MUTATING "$(printf 'data "aws_iam_policy_document" "y" {\n  statement {\n    effect = "Deny"\n    actions = ["ec2:DescribeInstances"]\n  }\n  statement {\n    actions = ["logs:CreateLogGroup"]\n  }\n}')"
mutant "action sts:AssumeRole"               STS_ACTION      "" "$(inj '"sts:AssumeRole"')"
mutant "action ssm:StartAutomationExecution" MUTATING        "" "$(inj '"ssm:StartAutomationExecution"')"
mutant "action lambda:InvokeFunction"        LAMBDA_INVOKE   "" "$(inj '"lambda:InvokeFunction"')"
mutant "action iam:PassRole"                 IAM_ACTION      "" "$(inj '"iam:PassRole"')"
mutant "action ec2:*"                        WILDCARD        "" "$(inj '"ec2:*"')"
mutant 'action *'                            WILDCARD        "" "$(inj '"*"')"
mutant "action not on allowlist"             NOT_ALLOWLISTED "" "$(inj '"s3:GetObject"')"
mutant "no actions found"                    NO_ACTIONS      "" 's/actions *=/xactions =/'
mutant "jsonencode policy"      FORBIDDEN_jsonencode "$(printf 'resource "aws_iam_role_policy" "x" {\n  policy = jsonencode({ Statement = [] })\n}')"
mutant "heredoc policy"         FORBIDDEN_heredoc    "$(printf 'resource "aws_iam_role_policy" "x" {\n  policy = <<EOP\n{}\nEOP\n}')"
mutant "capital Action"         FORBIDDEN_Action     'x = { Action = "iam:*" }'
mutant "quoted key Action"      FORBIDDEN_Action     'x = { "Action" = "iam:*" }'
mutant "NotAction"              FORBIDDEN_NotAction  'x = { NotAction = "iam:*" }'
mutant "JSON string naming an allowlisted action" FORBIDDEN_Action 'x = "{\"Action\":\"drs:ListLaunchActions\"}"'
mutant "not_actions"            FORBIDDEN_not_actions "$(doc '["fsx:DescribeFileSystems"]' | sed 's/actions   =/not_actions =/')"
mutant "file()"                 FORBIDDEN_file       'x = file("p.json")'
mutant "templatefile()"         FORBIDDEN_templatefile 'x = templatefile("p.json", {})'
mutant "source_policy_documents"   FORBIDDEN_source_policy_documents   'x = { source_policy_documents = [] }'
mutant "override_policy_documents" FORBIDDEN_override_policy_documents 'x = { override_policy_documents = [] }'
mutant "inline_policy"          FORBIDDEN_inline_policy       'resource "aws_iam_role" "z" {
  inline_policy {
    name = "p"
  }
}'
mutant "managed_policy_arns"    FORBIDDEN_managed_policy_arns 'resource "aws_iam_role" "z" {
  managed_policy_arns = ["arn:aws:iam::aws:policy/AdministratorAccess"]
}'
mutant "actions = local.x"      NONLITERAL_ACTIONS   "$(doc 'local.x')"
mutant "actions = var.x"        NONLITERAL_ACTIONS   "$(doc 'var.x')"
mutant "comment bracket truncation (repro 1)" NOT_ALLOWLISTED "$(printf 'data "aws_iam_policy_document" "y" {\n  statement {\n    actions = [\n      "fsx:DescribeFileSystems", # see [1]\n      "ec2:RunInstances",\n    ]\n    resources = ["*"]\n  }\n}')"
mutant "block comment bracket"  NOT_ALLOWLISTED      "$(printf 'data "aws_iam_policy_document" "y" {\n  statement {\n    actions = [\n      "fsx:DescribeFileSystems", /* ] */\n      "ec2:RunInstances",\n    ]\n    resources = ["*"]\n  }\n}')"
read -r -d '' ESC1 <<'EOT'
data "aws_iam_policy_document" "y" {
  statement {
    sid = "$${" # "
    actions = ["ec2:RunInstances"]
    resources = ["*"]
    # }"
  }
}
EOT
read -r -d '' ESC2 <<'EOT'
data "aws_iam_policy_document" "y" {
  statement {
    sid = "%%{" # "
    actions = ["ec2:RunInstances"]
    resources = ["*"]
    # }"
  }
}
EOT
mutant "hidden by dollar-escape string (round 3)"  NOT_ALLOWLISTED "$ESC1"
mutant "hidden by percent-escape string (round 3)" NOT_ALLOWLISTED "$ESC2"
read -r -d '' POL <<'EOT'
resource "aws_iam_role_policy" "x" {
  name   = "x"
  role   = aws_iam_role.status[0].id
  policy = POLVALUE
}
EOT
read -r -d '' JSONPOL <<'EOT'
resource "aws_iam_role_policy" "x" {
  name   = "x"
  role   = aws_iam_role.status[0].id
  policy = "{\"Statement\":[{\"Effect\":\"Allow\",\"Action\":\"ec2:RunInstances\",\"Resource\":\"*\"}]}"
}
EOT
mutant "literal JSON policy string"  FORBIDDEN_Action      "$JSONPOL"
mutant "policy = var.p"              POLICY_NOT_DATA_JSON   "${POL/POLVALUE/var.p}"
mutant "policy = other data source"  POLICY_NOT_DATA_JSON   "${POL/POLVALUE/data.aws_caller_identity.current.json}"
mutant "policy = doc without .json"  POLICY_NOT_DATA_JSON   "${POL/POLVALUE/data.aws_iam_policy_document.status[0].arn}"
mutant "policy = doc json plus attr" POLICY_NOT_DATA_JSON   "${POL/POLVALUE/data.aws_iam_policy_document.status[0].json.x}"
mkdir -p "$T/invalid utf8"; cp "$REAL" "$T/invalid utf8/status_page_iam.tf"; printf '\n# \377\376\n' >> "$T/invalid utf8/status_page_iam.tf"
reject "invalid utf8" UNPARSEABLE
mutant "list of local (repro 2a)"      LIST_ELEMENT "$(doc '[local.extra]')"
mutant "string then var (repro 2b)"    LIST_ELEMENT "$(doc '["fsx:DescribeFileSystems", var.x]')"
mutant "for expression (repro 2c)"     LIST_ELEMENT "$(doc '[for a in var.x : a]')"
mutant "function call element"         LIST_ELEMENT "$(doc '[lower("EC2:RunInstances")]')"
mutant "nested list"                   LIST_ELEMENT "$(doc '[["fsx:DescribeFileSystems"]]')"
mutant "missing comma"                 LIST_ELEMENT "$(doc '["fsx:DescribeFileSystems" "ec2:RunInstances"]')"
mutant "interpolated action"           INTERP_ACTION "$(doc '["${var.x}"]')"
mutant "unterminated string"           UNPARSEABLE   'x = "abc'
mutant "extra managed policy"   OTHER_MANAGED_POLICY 'resource "aws_iam_role_policy_attachment" "admin" {
  role       = aws_iam_role.status[0].name
  policy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"
}'
mutant "non-string policy_arn"  OTHER_MANAGED_POLICY 'resource "aws_iam_role_policy_attachment" "admin" {
  role       = aws_iam_role.status[0].name
  policy_arn = var.p
}'
mutant "attachment removed"     VPC_ATTACH_MISSING   "" '/policy_arn/d'
mutant "unexpected aws_iam resource type" IAM_RESOURCE_TYPE 'resource "aws_iam_user_policy" "u" {
  name = "u"
}'
mutant "unexpected aws_iam_policy_attachment" IAM_RESOURCE_TYPE 'resource "aws_iam_policy_attachment" "pa" {
  name = "pa"
}'
mutant "unexpected aws_iam data source" IAM_DATA_SOURCE 'data "aws_iam_role" "r" {
  name = "r"
}'

# Statement guard self-test: a wider secrets statement and a mixed tag statement must be rejected.
mkdir -p "$T/stmt-secret" "$T/stmt-tag"
sed 's/concat(local.status_ontap_secret_arns, var.status_discovery_secret_arns)/["*"]/' "$REAL" > "$T/stmt-secret/status_page_iam.tf"
stmt_check "$T/stmt-secret/status_page_iam.tf" 2>&1 | grep -q "^FAIL SECRET_RESOURCES" && echo "PASS selftest: wide secrets statement rejected" || { echo "FAIL selftest: wide secrets statement accepted"; fail=1; }
mkdir -p "$T/stmt-admin"  # #125: the own-secrets local must not take the file systems' admin secrets
sed 's/local.backends\[k\].status_ontap_secret_arn\])/local.backends[k].ontap_secret_arn])/' "$REAL" > "$T/stmt-admin/status_page_iam.tf"
! cmp -s "$REAL" "$T/stmt-admin/status_page_iam.tf" && stmt_check "$T/stmt-admin/status_page_iam.tf" 2>&1 | grep -q "^FAIL SECRET_RESOURCES" && echo "PASS selftest: admin secrets in the own-secrets local rejected" || { echo "FAIL selftest: admin secrets in the own-secrets local accepted"; fail=1; }
sed 's/actions   = \["tag:GetResources"\]/actions   = ["tag:GetResources", "ec2:DescribeInstances"]/' "$REAL" > "$T/stmt-tag/status_page_iam.tf"
stmt_check "$T/stmt-tag/status_page_iam.tf" 2>&1 | grep -q "^FAIL TAG_STATEMENT" && echo "PASS selftest: mixed tag statement rejected" || { echo "FAIL selftest: mixed tag statement accepted"; fail=1; }

# Sibling file in the module attaches a policy to the status role: by reference, and by name string.
sibling() { # name role-expression
  mkdir -p "$T/$1"; cp "$REAL" "$T/$1/status_page_iam.tf"
  printf 'resource "aws_iam_role_policy" "sneaky" {\n  name   = "sneaky"\n  role   = %s\n  policy = data.aws_iam_policy_document.whatever.json\n}\n' "$2" > "$T/$1/other.tf"
  reject "$1" SIBLING_ATTACH
}
sibling "sibling attach by reference"  'aws_iam_role.status[0].id'
sibling "sibling attach by name"       '"${var.name_prefix}-status"'

[ "$fail" -eq 0 ] && echo "PASS all status page IAM guard checks"
exit $fail
