#!/usr/bin/env bash
set -euo pipefail
umask 077

usage() {
    printf 'Usage: %s <40-character-release-sha> [sec-env] [paper-env] [confirmed-universe.json]\n' "$0" >&2
    exit 2
}
[[ $# -ge 1 && $# -le 4 ]] || usage
release_sha="$1"
[[ "$release_sha" =~ ^[0-9a-f]{40}$ ]] || usage

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
home="${HOME:?HOME must be set}"
deploy_root="${LYNCHGROWTH_DEPLOY_ROOT:-$home/trading-factory-closure/lynchgrowth}"
release_root="$deploy_root/releases"
release="$release_root/$release_sha"
sec_source="${2:-$home/trading-factory-closure/paper-ledgers/config/lynchgrowth-sec.env}"
paper_source="${3:-$home/trading-factory-closure/paper-ledgers/config/lynchgrowth.env}"
universe_source="${4:-$home/trading-factory-closure/paper-ledgers/config/lynchgrowth-universe.json}"
config_dir="$home/.config/lynchgrowth"
unit_dir="$home/.config/systemd/user"
unit_dropin_dir="$unit_dir/lynchgrowth-research.service.d"
service_template="lynchgrowth-daily-research@.service"
timer_template="lynchgrowth-daily-research@.timer"
timer_instance="lynchgrowth-daily-research@$release_sha.timer"
systemctl_bin="${SYSTEMCTL_BIN:-systemctl}"

fail() { printf 'LynchGrowth daily research setup failed: %s\n' "$1" >&2; exit 1; }
[[ -d "$release" ]] || fail "the requested release is not installed"
[[ -f "$sec_source" && -r "$sec_source" ]] || fail "SEC environment source is absent or unreadable"
[[ -f "$paper_source" && -r "$paper_source" ]] || fail "existing PAPER ledger environment source is absent or unreadable"
[[ -f "$universe_source" && -r "$universe_source" ]] || fail "existing confirmed universe is absent or unreadable"

python3 - "$universe_source" <<'PY' || exit 1
import json
import sys
import uuid

try:
    with open(sys.argv[1], encoding="utf-8") as source:
        rows = json.load(source)
    if not isinstance(rows, list) or not rows:
        raise ValueError("universe must be a non-empty list")
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("universe rows must be objects")
        if (not isinstance(row.get("ticker"), str) or not row["ticker"].strip()
                or not isinstance(row.get("symbol"), str) or not row["symbol"].strip()
                or not isinstance(row.get("mic"), str) or len(row["mic"]) != 4
                or row.get("currency") not in ("EUR", "USD")
                or row.get("identity_confirmed") is not True):
            raise ValueError("universe row is incomplete or unconfirmed")
        uuid.UUID(str(row.get("instrument_id", "")))
        if not isinstance(row.get("valid_from"), str) or not row["valid_from"]:
            raise ValueError("universe identity validity is absent")
except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
    print(f"LynchGrowth daily research setup failed: confirmed universe is invalid ({type(exc).__name__})", file=sys.stderr)
    raise SystemExit(1)
PY

python3 - "$sec_source" "$paper_source" <<'PY' || exit 1
import re
import sys

def read_env(path):
    values = {}
    with open(path, encoding="utf-8") as source:
        for raw in source:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if key.startswith("export "):
                key = key[7:].strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values.setdefault(key, []).append(value)
    return values

sec, paper = read_env(sys.argv[1]), read_env(sys.argv[2])
agents = sec.get("SEC_USER_AGENT", [])
email_re = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
valid_sec = (len(agents) == 1 and len(agents[0]) >= 12
             and len(email_re.findall(agents[0])) == 1
             and not any(token in agents[0].lower() for token in
                         ("replace_with", "example.com", "example.org", "example.net", ".invalid", ".local")))
dsns = paper.get("LYNCH_PAPER_DSN", [])
valid_paper = len(dsns) == 1 and bool(dsns[0])
if not valid_sec or not valid_paper:
    print("LynchGrowth daily research setup failed: SEC contact or existing ledger DSN is invalid", file=sys.stderr)
    raise SystemExit(1)
if paper.get("LYNCH_PAPER_AUTOMATION_ENABLED", ["false"])[-1].lower() == "true":
    print("LynchGrowth daily research setup failed: source config must not enable PAPER execution", file=sys.stderr)
    raise SystemExit(1)
if paper.get("LYNCH_PAPER_DRY_RUN", ["true"])[-1].lower() == "false":
    print("LynchGrowth daily research setup failed: source config must not disable dry-run", file=sys.stderr)
    raise SystemExit(1)
PY

mkdir -p "$deploy_root/backups" "$config_dir" "$unit_dir" "$unit_dropin_dir"
backup="$(mktemp -d "$deploy_root/backups/daily-research.XXXXXXXX")"
chmod 700 "$backup"

files=(
    "$config_dir/sec.env"
    "$config_dir/paper.env"
    "$config_dir/universe.json"
    "$unit_dir/$service_template"
    "$unit_dir/$timer_template"
    "$unit_dropin_dir/20-paper-ledger.conf"
)
had=()
for index in "${!files[@]}"; do
    target="${files[$index]}"
    key="file.$index"
    if [[ -e "$target" || -L "$target" ]]; then
        had[$index]=1
        cp -a "$target" "$backup/$key"
    else
        had[$index]=0
    fi
done
was_timer_enabled=0
was_timer_active=0
"$systemctl_bin" --user is-enabled "$timer_instance" >/dev/null 2>&1 && was_timer_enabled=1 || true
"$systemctl_bin" --user is-active "$timer_instance" >/dev/null 2>&1 && was_timer_active=1 || true
research_was_active=0
"$systemctl_bin" --user is-active lynchgrowth-research.service >/dev/null 2>&1 && research_was_active=1 || true
{
    printf 'release_sha=%s\n' "$release_sha"
    printf 'timer_enabled=%s\ntimer_active=%s\nresearch_active=%s\n' \
        "$was_timer_enabled" "$was_timer_active" "$research_was_active"
    for index in "${!files[@]}"; do printf 'had_%s=%s\n' "$index" "${had[$index]}"; done
} > "$backup/state"
chmod 600 "$backup/state"
(
    cd "$backup"
    for index in "${!files[@]}"; do
        [[ "${had[$index]}" == 1 ]] || continue
        sha256sum "file.$index"
    done > SHA256SUMS
)
chmod 600 "$backup/SHA256SUMS"

changed=0
rollback() {
    status=$?
    trap - EXIT
    if (( status != 0 && changed )); then
        if (( ! was_timer_active )); then "$systemctl_bin" --user stop "$timer_instance" >/dev/null 2>&1 || true; fi
        if (( ! was_timer_enabled )); then "$systemctl_bin" --user disable "$timer_instance" >/dev/null 2>&1 || true; fi
        for index in "${!files[@]}"; do
            target="${files[$index]}"
            if (( had[$index] )); then cp -a "$backup/file.$index" "$target"; else rm -f "$target"; fi
        done
        "$systemctl_bin" --user daemon-reload >/dev/null 2>&1 || true
        if (( research_was_active )); then "$systemctl_bin" --user restart lynchgrowth-research.service >/dev/null 2>&1 || true; fi
        if (( was_timer_enabled )); then "$systemctl_bin" --user enable "$timer_instance" >/dev/null 2>&1 || true; fi
        if (( was_timer_active )); then "$systemctl_bin" --user start "$timer_instance" >/dev/null 2>&1 || true; fi
    fi
    exit "$status"
}
trap rollback EXIT

install_or_preserve() {
    source="$1"
    target="$2"
    mode="$3"
    if [[ -e "$target" || -L "$target" ]]; then
        cmp -s "$source" "$target" || fail "an existing config/unit differs and was preserved: $target"
        return
    fi
    install -m "$mode" "$source" "$target"
    changed=1
}

install_or_preserve "$sec_source" "$config_dir/sec.env" 0600
install_or_preserve "$paper_source" "$config_dir/paper.env" 0600
install_or_preserve "$universe_source" "$config_dir/universe.json" 0600
install_or_preserve "$release/deploy/systemd/$service_template" "$unit_dir/$service_template" 0644
install_or_preserve "$release/deploy/systemd/$timer_template" "$unit_dir/$timer_template" 0644
install_or_preserve "$release/deploy/systemd/lynchgrowth-research.service.d/20-paper-ledger.conf" \
    "$unit_dropin_dir/20-paper-ledger.conf" 0644

"$systemctl_bin" --user daemon-reload
"$systemctl_bin" --user restart lynchgrowth-research.service
"$systemctl_bin" --user enable --now "$timer_instance"
"$systemctl_bin" --user is-active --quiet lynchgrowth-research.service || fail "research API did not return to active state"
"$systemctl_bin" --user is-enabled --quiet "$timer_instance" || fail "research timer is not enabled"
"$systemctl_bin" --user is-active --quiet "$timer_instance" || fail "research timer is not active"
next_run="$("$systemctl_bin" --user show "$timer_instance" -p NextElapseUSecRealtime)"
[[ -n "$next_run" ]] || fail "systemd did not report the next timer run"

trap - EXIT
printf 'LynchGrowth daily research timer enabled; PAPER remains dry-run only; backup=%s; %s\n' \
    "$backup" "$next_run"
