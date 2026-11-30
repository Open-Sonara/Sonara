#!/usr/bin/env bash
# Sets up self-hosted GitHub Actions runners for Sonara's CI on a Debian or Ubuntu machine of its own
# (a spare PC, a mini PC or a VM). Read README.md next to this file first.
#
#   sudo RUNNER_TOKEN=<registration token> bash setup.sh [options]
#   sudo RUNNER_TOKEN=<removal token> bash setup.sh --remove
#
# Options:
#   --url URL            Repository or organization the runners serve (default https://github.com/Open-Sonara/Sonara)
#   --count N            Runners on this machine, i.e. jobs at a time (default 2)
#   --labels LIST        Extra labels, comma-separated (default sonara; the workflows ask for it)
#   --cpu-quota P%       CPU cap for the runners together, e.g. 300% for three cores (default: all cores but one)
#   --memory-max SIZE    Memory cap for the runners together, e.g. 12G (default: three quarters of the memory)
#   --remove             Unregister and remove this machine's runners
#
# Running it again is safe: it refreshes packages and adds runners up to --count; registered runners stay.
set -euo pipefail

URL="https://github.com/Open-Sonara/Sonara"
COUNT=2
LABELS="sonara"
CPU_QUOTA=""
MEMORY_MAX=""
REMOVE=false

RUNNER_USER="gha-runner"
BASE_DIR="/opt/actions-runner"
SLICE="sonara-ci.slice"
TOKEN=""

die() { echo "setup.sh: $*" >&2; exit 1; }
log() { echo "==> $*"; }
usage() { sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
    case "$1" in
        --url) URL="${2:?--url needs a value}"; shift 2 ;;
        --count) COUNT="${2:?--count needs a value}"; shift 2 ;;
        --labels) LABELS="${2:?--labels needs a value}"; shift 2 ;;
        --cpu-quota) CPU_QUOTA="${2:?--cpu-quota needs a value}"; shift 2 ;;
        --memory-max) MEMORY_MAX="${2:?--memory-max needs a value}"; shift 2 ;;
        --remove) REMOVE=true; shift ;;
        -h | --help) usage; exit 0 ;;
        *) die "unknown option $1 (see --help)" ;;
    esac
done

[[ "$URL" =~ ^https://github\.com/[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)?$ ]] || die "--url must be https://github.com/<owner> or https://github.com/<owner>/<repo>"
[[ "$COUNT" =~ ^[1-9][0-9]?$ ]] || die "--count must be a number from 1 to 99"
[[ "$LABELS" =~ ^[A-Za-z0-9_.-]+(,[A-Za-z0-9_.-]+)*$ ]] || die "--labels must be a comma-separated list of names"
[ -z "$CPU_QUOTA" ] || [[ "$CPU_QUOTA" =~ ^[1-9][0-9]*%$ ]] || die "--cpu-quota must look like 300%"
[ -z "$MEMORY_MAX" ] || [[ "$MEMORY_MAX" =~ ^[1-9][0-9]*[KMGT]?$ ]] || die "--memory-max must look like 12G"

[ "$(id -u)" -eq 0 ] || die "run as root (sudo)"
[ -d /run/systemd/system ] || die "systemd isn't running (on WSL: set [boot] systemd=true in /etc/wsl.conf and restart WSL)"

# The token is read once, only when a runner needs registering or removing.
read_token() {
    [ -z "$TOKEN" ] || return 0
    if [ -n "${RUNNER_TOKEN:-}" ]; then
        TOKEN="$RUNNER_TOKEN"
    elif [ -t 0 ]; then
        read -rsp "Runner token: " TOKEN
        echo
    fi
    [ -n "$TOKEN" ] || die "set RUNNER_TOKEN (see README.md for where to get one)"
}

if $REMOVE; then
    shopt -s nullglob
    for dir in "$BASE_DIR"/runner-*; do
        log "Removing $dir"
        if [ -f "$dir/.service" ]; then
            unit="$(cat "$dir/.service")"
            (cd "$dir" || exit; ./svc.sh stop || true; ./svc.sh uninstall || true)
            rm -rf "/etc/systemd/system/$unit.d"
        fi
        if [ -f "$dir/.runner" ]; then
            read_token
            (cd "$dir" && runuser -u "$RUNNER_USER" -- env HOME="/home/$RUNNER_USER" ./config.sh remove --token "$TOKEN") \
                || echo "WARNING: GitHub didn't accept the removal; delete the runner under Settings → Actions → Runners" >&2
        fi
        rm -rf "$dir"
    done
    systemctl disable --now sonara-ci-prune.timer 2>/dev/null || true
    rm -f /etc/systemd/system/sonara-ci-prune.service /etc/systemd/system/sonara-ci-prune.timer "/etc/systemd/system/$SLICE"
    systemctl daemon-reload
    log "Done. Docker, the packages and the $RUNNER_USER user are left in place."
    exit 0
fi

# shellcheck source=/dev/null
. /etc/os-release
if [ "${ID:-}" = ubuntu ] || [[ " ${ID_LIKE:-} " == *" ubuntu "* ]]; then
    DOCKER_DISTRO=ubuntu
    CODENAME="${UBUNTU_CODENAME:-${VERSION_CODENAME:-}}"
elif [ "${ID:-}" = debian ] || [ "${ID:-}" = raspbian ]; then
    DOCKER_DISTRO=debian
    CODENAME="${VERSION_CODENAME:-}"
else
    die "this script supports Debian and Ubuntu (found ${PRETTY_NAME:-an unknown system})"
fi
[ -n "$CODENAME" ] || die "couldn't tell the release codename from /etc/os-release"

case "$(uname -m)" in
    x86_64) ARCH=x64 ;;
    aarch64 | arm64) ARCH=arm64 ;;
    *) die "unsupported processor $(uname -m): x86_64 and arm64 only" ;;
esac

if grep -qi microsoft /proc/version 2>/dev/null; then
    echo "WARNING: this is WSL. Jobs can use Docker, which is root here, and WSL mounts your Windows drives" >&2
    echo "         under /mnt: anything a job runs could read or change them. A VM of its own is safer." >&2
fi

export DEBIAN_FRONTEND=noninteractive

log "Installing packages"
apt-get update -q
# git for checkouts, ffmpeg and fpcalc for the server tests that use them, python3-venv for Playwright's installer,
# xvfb for Sonara-Desktop's Electron tests (Electron needs a display).
apt-get install -y -q --no-install-recommends \
    ca-certificates curl git jq tar unzip zip xz-utils gnupg build-essential \
    python3 python3-venv ffmpeg libchromaprint-tools xvfb xauth

if ! command -v docker > /dev/null; then
    log "Installing Docker from download.docker.com"
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL "https://download.docker.com/linux/$DOCKER_DISTRO/gpg" -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/$DOCKER_DISTRO $CODENAME stable" \
        > /etc/apt/sources.list.d/docker.list
    apt-get update -q
    apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
docker compose version > /dev/null 2>&1 || die "Docker is installed without the compose plugin (install docker-compose-plugin)"
docker buildx version > /dev/null 2>&1 || die "Docker is installed without the buildx plugin (install docker-buildx-plugin)"
systemctl enable --now docker
DOCKER_BIN="$(command -v docker)"

# Jobs have no sudo, so `playwright install --with-deps` can't run there. The Python package ships
# Playwright's own installer; it runs apt-get for Chromium's libraries.
log "Installing Chromium's system libraries for Playwright"
venv="$(mktemp -d)"
python3 -m venv "$venv"
"$venv/bin/pip" install -q --disable-pip-version-check playwright
"$venv/bin/playwright" install-deps chromium
rm -rf "$venv"

if ! id "$RUNNER_USER" > /dev/null 2>&1; then
    log "Creating the $RUNNER_USER user"
    useradd --system --create-home --home-dir "/home/$RUNNER_USER" --shell /bin/bash "$RUNNER_USER"
fi
usermod -aG docker "$RUNNER_USER"

cores="$(nproc)"
mem_kb="$(awk '/^MemTotal:/ { print $2 }' /proc/meminfo)"
[ -n "$CPU_QUOTA" ] || CPU_QUOTA="$(((cores > 1 ? cores - 1 : 1) * 100))%"
[ -n "$MEMORY_MAX" ] || MEMORY_MAX="$((mem_kb * 3 / 4 / 1024))M"
log "Capping the runners at CPUQuota=$CPU_QUOTA, MemoryMax=$MEMORY_MAX ($SLICE)"
cat > "/etc/systemd/system/$SLICE" << EOF
[Unit]
Description=Sonara CI runners and the processes their jobs start
Before=slices.target

[Slice]
CPUQuota=$CPU_QUOTA
MemoryMax=$MEMORY_MAX
EOF

cat > /etc/systemd/system/sonara-ci-prune.service << EOF
[Unit]
Description=Remove Docker images and build cache older than a week (Sonara CI)

[Service]
Type=oneshot
ExecStart=$DOCKER_BIN image prune --all --force --filter until=168h
ExecStart=$DOCKER_BIN builder prune --all --force --filter until=168h
EOF
cat > /etc/systemd/system/sonara-ci-prune.timer << 'EOF'
[Unit]
Description=Weekly Docker clean-up for Sonara CI

[Timer]
OnCalendar=weekly
RandomizedDelaySec=1h
Persistent=true

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now sonara-ci-prune.timer

log "Downloading the GitHub Actions runner"
release="$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest)"
version="$(jq -r .tag_name <<< "$release")"
version="${version#v}"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "couldn't read the runner's latest version"
# The release notes list each archive's SHA-256 between <!-- BEGIN SHA linux-x64 --> markers.
sha="$(jq -r .body <<< "$release" | sed -n "s/.*<!-- BEGIN SHA linux-$ARCH -->\([0-9a-f]\{64\}\)<!-- END SHA linux-$ARCH -->.*/\1/p" | head -n 1)"
[ -n "$sha" ] || die "couldn't find the linux-$ARCH checksum in the runner's release notes"
download="$(mktemp -d)"
trap 'rm -rf "$download"' EXIT
tarball="$download/actions-runner-linux-$ARCH-$version.tar.gz"
curl -fsSL -o "$tarball" "https://github.com/actions/runner/releases/download/v$version/actions-runner-linux-$ARCH-$version.tar.gz"
echo "$sha  $tarball" | sha256sum -c --quiet - || die "the runner download doesn't match its published checksum"

install -d -m 0755 "$BASE_DIR"
host="$(hostname | tr -cd '[:alnum:]-' | cut -c1-40)"
[ -n "$host" ] || host=runner
deps_installed=false
for i in $(seq 1 "$COUNT"); do
    dir="$BASE_DIR/runner-$i"
    if [ -f "$dir/.runner" ]; then
        log "runner-$i is already registered"
    else
        log "Registering runner-$i as $host-$i"
        read_token
        install -d -m 0750 -o "$RUNNER_USER" -g "$RUNNER_USER" "$dir"
        tar -xzf "$tarball" -C "$dir"
        chown -R "$RUNNER_USER:$RUNNER_USER" "$dir"
        if ! $deps_installed; then
            (cd "$dir" && ./bin/installdependencies.sh)
            deps_installed=true
        fi
        (cd "$dir" && runuser -u "$RUNNER_USER" -- env HOME="/home/$RUNNER_USER" ./config.sh --unattended --replace \
            --url "$URL" --token "$TOKEN" --name "$host-$i" --labels "$LABELS" --work _work)
    fi
    if [ ! -f "$dir/.service" ]; then
        (cd "$dir" && ./svc.sh install "$RUNNER_USER")
    fi
    unit="$(cat "$dir/.service")"
    install -d "/etc/systemd/system/$unit.d"
    printf '[Service]\nSlice=%s\n' "$SLICE" > "/etc/systemd/system/$unit.d/sonara-ci.conf"
    systemctl daemon-reload
    systemctl enable "$unit" > /dev/null 2>&1
    # Runners already running keep going (a restart would kill a job in progress).
    systemctl start "$unit"
done

log "Done: $COUNT runner(s) for $URL with labels self-hosted, Linux, $LABELS."
log "They should show as Idle under Settings → Actions → Runners. Logs: journalctl -u 'actions.runner.*' -f"
log "Workflows use them once the repository variable CI_RUNNER is self-hosted (see README.md)."
log "A changed cap applies to runners that were already running after: systemctl restart 'actions.runner.*' (when idle)"
