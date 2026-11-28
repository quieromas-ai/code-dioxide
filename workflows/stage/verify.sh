#!/usr/bin/env bash
# verify.sh <worktree> <command_file> <evidence_root> [<name>]
#
# Runs the project's declared verify command (the text of <command_file>, frozen from the
# dioxide home's projects.yaml when the task was submitted) with `bash -c` in <worktree>, in the
# foreground. Its stdout and stderr go to <evidence_root>/<name>/verify.log; the result goes to
# <evidence_root>/<name>/result.json and, as one JSON object, to stdout:
#
#   {"head_sha":..., "tree_clean":bool, "command":..., "command_exit_code":int,
#    "log_path":..., "duration_s":int, "mode":"executed"|"reused"}
#
# <name> defaults to the first free verify-<k>. The workflow passes its epoch-free stage label.
#
#   * tree_clean is measured before the command runs (`git status --porcelain` is empty). A dirty
#     tree is not red by itself; such a result is never reused.
#   * reused: a result.json under <evidence_root>/verify-*/ that executed the same command for the
#     same head_sha on a clean tree and exited 0 is returned without running the command again
#     (mode "reused", its log_path is the log of the run that executed). A red result is never
#     reused, so a flaky command gets a new run.
#   * Any non-zero exit of the command is red (command_exit_code != 0); no exit code is benign.
#     Whether the project's tool served a cached result cannot be told generically: the log shows.
#   * This script exits 0 whenever the command ran, whatever its result. A non-zero exit means the
#     stage itself failed: usage errors (2) and unexpected failures only.
# Writes only under <evidence_root>; never touches the worktree itself.
set -euo pipefail

usage() {
  echo "usage: verify.sh <worktree> <command_file> <evidence_root> [<name>]" >&2
  exit 2
}

[ "$#" -eq 3 ] || [ "$#" -eq 4 ] || usage
worktree=$1
command_file=$2
evidence_root=$3
name=${4:-}

for path in "$worktree" "$evidence_root"; do
  case "$path" in /*) ;; *)
    echo "verify.sh: paths must be absolute: $path" >&2
    exit 2
    ;;
  esac
done
[ -f "$command_file" ] || {
  echo "verify.sh: command file not found: $command_file" >&2
  exit 2
}
cmd=$(cat "$command_file")
[ -n "${cmd//[[:space:]]/}" ] || {
  echo "verify.sh: command file is empty: $command_file" >&2
  exit 2
}
if [ -n "$name" ]; then
  case "$name" in
    .* | *[!A-Za-z0-9._-]*)
      echo "verify.sh: invalid name: $name" >&2
      exit 2
      ;;
  esac
fi
[ -d "$worktree" ] || {
  echo "verify.sh: worktree not found: $worktree" >&2
  exit 2
}

# JSON string escaping without jq: backslash, quote, newline, CR, tab; other control chars dropped.
json_escape() {
  local s bs dq
  bs=$'\\'
  dq='"'
  s=$(printf '%s' "$1" | LC_ALL=C tr -d '\000-\010\013\014\016-\037')
  s=${s//"$bs"/"$bs$bs"}
  s=${s//"$dq"/"$bs$dq"}
  s=${s//$'\n'/"${bs}n"}
  s=${s//$'\r'/"${bs}r"}
  s=${s//$'\t'/"${bs}t"}
  printf '%s' "$s"
}

head_sha=$(git -C "$worktree" rev-parse HEAD) || {
  echo "verify.sh: cannot read HEAD of $worktree" >&2
  exit 1
}
status=$(git -C "$worktree" status --porcelain) || {
  echo "verify.sh: git status failed in $worktree" >&2
  exit 1
}
tree_clean=false
[ -n "$status" ] || tree_clean=true

mkdir -p "$evidence_root"
if [ -z "$name" ]; then
  k=1
  while [ -e "$evidence_root/verify-$k" ]; do k=$((k + 1)); done
  name="verify-$k"
fi
stage_dir="$evidence_root/$name"
result_file="$stage_dir/result.json"
command_json=$(json_escape "$cmd")

# A green, executed result for this head on a clean tree (the result files are written by this
# script on one line in a fixed field order; quotes inside a JSON string are escaped, so these
# fixed substrings cannot match inside the command text).
reusable() {
  local file line prefix
  [ "$tree_clean" = true ] || return 1
  prefix="{\"head_sha\":\"$head_sha\",\"tree_clean\":true,\"command\":\"$command_json\","
  prefix="$prefix\"command_exit_code\":0,"
  for file in "$evidence_root"/verify-*/result.json; do
    [ -f "$file" ] || continue
    line=$(head -n 1 "$file")
    case "$line" in
      "$prefix"*"\"mode\":\"executed\"}")
        printf '%s\t%s\n' "$file" "$line"
        return 0
        ;;
    esac
  done
  return 1
}

if found=$(reusable); then
  found_file=${found%%$'\t'*}
  line=${found#*$'\t'}
  reused="${line%\"mode\":\"executed\"\}}\"mode\":\"reused\"}"
  # Under the same name (a re-run of this stage) the executed record is kept as it is, so that
  # it stays reusable; elsewhere this stage gets its own result file.
  if [ "$found_file" != "$result_file" ]; then
    mkdir -p "$stage_dir"
    printf '%s\n' "$reused" >"$result_file"
  fi
  printf '%s\n' "$reused"
  exit 0
fi

mkdir -p "$stage_dir"
rm -f "$result_file" # an old result must never sit beside a log it no longer describes
log="$stage_dir/verify.log"
start=$SECONDS
set +e
(cd "$worktree" && bash -c "$cmd") </dev/null >"$log" 2>&1
code=$?
set -e
duration=$((SECONDS - start))

format='{"head_sha":"%s","tree_clean":%s,"command":"%s","command_exit_code":%d,'
format=$format'"log_path":"%s","duration_s":%d,"mode":"executed"}'
# shellcheck disable=SC2059 # the format is the fixed literal above
result=$(printf "$format" "$head_sha" "$tree_clean" "$command_json" "$code" \
  "$(json_escape "$log")" "$duration")
printf '%s\n' "$result" >"$result_file"
printf '%s\n' "$result"
