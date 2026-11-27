#!/usr/bin/env bash
# Set up Job Finder on macOS or Linux (on Windows, use setup.ps1).
#
#   ./setup.sh             check what's installed, install only what's missing or
#                          too old, then install the project's dependencies
#   ./setup.sh --dry-run   only show what it finds and what it would do
#   ./setup.sh --yes       don't ask before installing anything
#
# What the project needs, and what's installed when it's missing or too old:
#
#   Python 3.11+     The backend's locked packages need it (starlette, httpx2, ...).
#                    If none is found: pyenv (when it isn't installed), then
#                    Python 3.12 with it. Your default python isn't changed.
#   pipenv           Installed with pipx (pipx itself is installed if needed).
#   Node.js 22.13+   On an LTS line (22, 24, 26, ...): firebase-admin needs 22+,
#                    vitest and jsdom 22.13+, and they don't support the odd,
#                    short-lived releases (23, 25). npm comes with it.
#                    If it's missing or too old: nvm (when it isn't installed),
#                    then the current LTS with it, made nvm's default.
#
# Then: `pipenv install --dev` in backend/ and `npm install` in frontend/.
# Safe to run again: anything already set up is left as it is.

set -euo pipefail

MIN_PYTHON="3.11"
MIN_PYTHON_TUPLE="${MIN_PYTHON%%.*}, ${MIN_PYTHON#*.}"   # 3, 11
PYENV_PYTHON="3.12"      # what pyenv installs (the Pipfile.lock was resolved on 3.12)
MIN_NODE="22.13"         # on an even (LTS) major; see node_ok
NVM_VERSION="v0.40.3"
PYENV_INSTALLER="https://pyenv.run"
NVM_INSTALLER="https://raw.githubusercontent.com/nvm-sh/nvm/${NVM_VERSION}/install.sh"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DRY_RUN=0
ASSUME_YES=0

usage() {
  sed -n '2,/^$/s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"
}

for arg in "$@"; do
  case "$arg" in
    --dry-run|-n) DRY_RUN=1 ;;
    --yes|-y) ASSUME_YES=1 ;;
    --help|-h) usage; exit 0 ;;
    *) printf 'setup.sh: unknown option %s (see --help)\n' "$arg" >&2; exit 2 ;;
  esac
done

# --- Output and running commands ---------------------------------------------------------

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die() { printf '\nsetup.sh: %s\n' "$*" >&2; exit 1; }

# Show a command, then run it (with --dry-run, only show it).
run() {
  printf '  $ %s\n' "$*"
  if [ "$DRY_RUN" = 0 ]; then "$@"; fi
}

# The same for a command line that needs a shell (pipes, cd, ...).
run_sh() {
  printf '  $ %s\n' "$1"
  if [ "$DRY_RUN" = 0 ]; then bash -c "$1"; fi
}

have() { command -v "$1" >/dev/null 2>&1; }

# --- The machine -----------------------------------------------------------------------------

case "$(uname -s)" in
  Darwin) OS=macos; OS_NAME="macOS" ;;
  Linux) OS=linux; OS_NAME="Linux" ;;
  MINGW*|MSYS*|CYGWIN*)
    die "this is Windows: run setup.ps1 in PowerShell instead:
    powershell -ExecutionPolicy Bypass -File setup.ps1" ;;
  *) die "$(uname -s) isn't supported; see README.md for what to install by hand." ;;
esac
ARCH="$(uname -m)"

# Homebrew isn't always on PATH (say, in a shell that didn't load its profile).
BREW=""
if have brew; then
  BREW="$(command -v brew)"
else
  for candidate in /opt/homebrew/bin/brew /usr/local/bin/brew /home/linuxbrew/.linuxbrew/bin/brew; do
    if [ -x "$candidate" ]; then BREW="$candidate"; break; fi
  done
fi

# The system package manager, for build tools and pipx on Linux.
PKG=""
for manager in apt-get dnf yum pacman zypper; do
  if have "$manager"; then PKG="$manager"; break; fi
done

# Run a system package manager command as root (asking for your password).
as_root() {
  if [ "$(id -u)" = 0 ]; then run "$@"
  elif have sudo; then run sudo "$@"
  else die "this needs root, and sudo isn't installed: run as root, or install by hand: $*"
  fi
}

if [ -n "$BREW" ] && [ "$OS" = macos ]; then
  MANAGER_NAME="Homebrew"
elif [ -n "$PKG" ]; then
  MANAGER_NAME="$PKG"
elif [ -n "$BREW" ]; then
  MANAGER_NAME="Homebrew"
else
  MANAGER_NAME="no package manager found"
fi

# The file the user's login shell reads, for nvm's setup lines.
shell_profile() {
  case "$(basename "${SHELL:-bash}")" in
    zsh) say "$HOME/.zshrc" ;;
    bash) if [ "$OS" = macos ]; then say "$HOME/.bash_profile"; else say "$HOME/.bashrc"; fi ;;
    *) say "$HOME/.profile" ;;
  esac
}

# --- Versions ----------------------------------------------------------------------------

# 0 when version $1 (e.g. 3.12.4) is at least $2 (e.g. 3.11).
version_at_least() {
  local a1 a2 b1 b2
  IFS=. read -r a1 a2 _ <<<"$1.0.0"
  IFS=. read -r b1 b2 _ <<<"$2.0.0"
  [ "$a1" -gt "$b1" ] || { [ "$a1" -eq "$b1" ] && [ "$a2" -ge "$b2" ]; }
}

# --- Python ------------------------------------------------------------------------------

# Prints three lines for a Python: its version, the interpreter itself (outside
# any virtualenv it belongs to), and 1 if it's "externally managed" (a system
# Python that pip won't install into; pipx comes from the package manager then).
PYTHON_PROBE='import os, sys, sysconfig
print("%d.%d.%d" % tuple(sys.version_info[:3]))
print(getattr(sys, "_base_executable", "") or sys.executable)
print(int(os.path.exists(os.path.join(sysconfig.get_path("stdlib"), "EXTERNALLY-MANAGED"))))'

PY=""               # the Python to use (3.11+), once found or installed
PY_VERSION=""
PY_MANAGED=0
OLD_PYTHON=""       # the newest too-old one found, to say so

probe_python() {
  local candidate="$1" out version exe managed
  # On a Mac without the Command Line Tools, /usr/bin/python3 only offers to
  # install them (in a dialog), so leave it alone.
  if [ "$OS" = macos ] && [ "$candidate" = /usr/bin/python3 ] && ! xcode-select -p >/dev/null 2>&1; then
    return 1
  fi
  out="$("$candidate" -c "$PYTHON_PROBE" 2>/dev/null)" || return 1
  version="$(say "$out" | sed -n 1p)"
  exe="$(say "$out" | sed -n 2p)"
  managed="$(say "$out" | sed -n 3p)"
  case "$version" in [0-9]*.[0-9]*.[0-9]*) ;; *) return 1 ;; esac
  if version_at_least "$version" "$MIN_PYTHON"; then
    PY="$exe"; PY_VERSION="$version"; PY_MANAGED="${managed:-0}"
    return 0
  fi
  if [ -z "$OLD_PYTHON" ]; then OLD_PYTHON="$version ($candidate)"; fi
  return 1
}

PYENV_ROOT="${PYENV_ROOT:-$HOME/.pyenv}"

find_pyenv() {
  if have pyenv; then command -v pyenv
  elif [ -x "$PYENV_ROOT/bin/pyenv" ]; then say "$PYENV_ROOT/bin/pyenv"
  else return 1
  fi
}

find_python() {
  local name candidate
  # Your default first, then the versions the lock was tested with (a brand-new
  # Python may not have wheels for every package yet).
  for name in python3 python3.12 python3.13 python3.11 python3.14 python; do
    if candidate="$(command -v "$name")" && probe_python "$candidate"; then return 0; fi
  done
  # One pyenv installed earlier (maybe by this script), even if pyenv isn't set up in this shell.
  for candidate in "$PYENV_ROOT"/versions/3.*/bin/python3; do
    if [ -x "$candidate" ] && probe_python "$candidate"; then return 0; fi
  done
  return 1
}

# --- pipenv ------------------------------------------------------------------------------

PIPENV=""

find_pipenv() {
  local candidate
  for candidate in "$(command -v pipenv 2>/dev/null || true)" "$HOME/.local/bin/pipenv"; do
    if [ -n "$candidate" ] && [ -x "$candidate" ] && "$candidate" --version >/dev/null 2>&1; then
      PIPENV="$candidate"
      return 0
    fi
  done
  return 1
}

# --- Node.js -----------------------------------------------------------------------------

NODE_VERSION=""

# 0 when Node.js $1 (e.g. v22.14.0) will do: at least MIN_NODE, on an even major.
node_ok() {
  local version="${1#v}" major
  major="${version%%.*}"
  case "$major" in ''|*[!0-9]*) return 1 ;; esac
  [ $((major % 2)) -eq 0 ] && version_at_least "$version" "$MIN_NODE"
}

find_node() {
  have node || return 1
  NODE_VERSION="$(node --version 2>/dev/null)" || return 1
  node_ok "$NODE_VERSION" && have npm && npm --version >/dev/null 2>&1
}

NVM_DIR="${NVM_DIR:-$HOME/.nvm}"

find_nvm() {
  if [ -s "$NVM_DIR/nvm.sh" ]; then say "$NVM_DIR/nvm.sh"; return 0; fi
  if [ -n "$BREW" ]; then
    local prefix
    prefix="$("$BREW" --prefix nvm 2>/dev/null)" || return 1
    if [ -s "$prefix/nvm.sh" ]; then say "$prefix/nvm.sh"; return 0; fi
  fi
  return 1
}

# --- What's here, and the plan -----------------------------------------------------------

say "Job Finder setup: $OS_NAME ($ARCH), $MANAGER_NAME"
say ""

NEED_PYTHON=0; NEED_PYENV=0; NEED_PIPENV=0; NEED_NODE=0; NEED_NVM=0
PYENV="$(find_pyenv || true)"
NVM_SH="$(find_nvm || true)"

if find_python; then
  say "  Python $MIN_PYTHON+     found $PY_VERSION ($PY)"
else
  NEED_PYTHON=1
  if [ -n "$OLD_PYTHON" ]; then found="found $OLD_PYTHON, too old"; else found="not found"; fi
  if [ -n "$PYENV" ]; then
    say "  Python $MIN_PYTHON+     $found -> install Python $PYENV_PYTHON with pyenv ($PYENV)"
  else
    NEED_PYENV=1
    say "  Python $MIN_PYTHON+     $found -> install pyenv, then Python $PYENV_PYTHON with it"
  fi
fi

if find_pipenv; then
  say "  pipenv          found ($PIPENV)"
else
  NEED_PIPENV=1
  say "  pipenv          not found -> install it with pipx"
fi

if find_node; then
  say "  Node.js $MIN_NODE+  found $NODE_VERSION, npm $(npm --version)"
else
  NEED_NODE=1
  if [ -n "$NODE_VERSION" ] && ! node_ok "$NODE_VERSION"; then
    found="found $NODE_VERSION, which won't do"
  elif [ -n "$NODE_VERSION" ]; then
    found="found $NODE_VERSION without npm"
  else
    found="not found"
  fi
  if [ -n "$NVM_SH" ]; then
    say "  Node.js $MIN_NODE+  $found -> install the current LTS with nvm"
  else
    NEED_NVM=1
    say "  Node.js $MIN_NODE+  $found -> install nvm, then the current LTS with it"
  fi
fi
say "  Then            pipenv install --dev (backend/), npm install (frontend/)"

INSTALLING=$((NEED_PYTHON + NEED_PIPENV + NEED_NODE))
if [ "$DRY_RUN" = 1 ]; then
  say ""
  say "Dry run: these are the commands it would run."
elif [ "$INSTALLING" -gt 0 ] && [ "$ASSUME_YES" = 0 ]; then
  if [ ! -t 0 ]; then
    die "some tools need installing (above). Run it in a terminal to confirm, or pass --yes."
  fi
  printf '\nInstall what is missing? [Y/n] '
  read -r answer
  case "$answer" in ''|[Yy]*) ;; *) say "Nothing was changed."; exit 0 ;; esac
fi

# --- Installing Python -------------------------------------------------------------------

install_build_tools() {
  step "Tools for building Python (pyenv compiles it)"
  if [ "$OS" = macos ]; then
    if ! xcode-select -p >/dev/null 2>&1; then
      run xcode-select --install
      [ "$DRY_RUN" = 1 ] || die "finish installing the Command Line Tools (a dialog opened), then run setup.sh again."
    fi
    if [ -n "$BREW" ]; then
      run "$BREW" install openssl readline sqlite3 xz tcl-tk@8 libb2 zstd zlib pkgconfig
    else
      warn "no Homebrew, so Python may be built without some of its libraries (SSL among them)."
      warn "If pip then can't download anything, install Homebrew (https://brew.sh) and run setup.sh again."
    fi
    return
  fi
  case "$PKG" in
    apt-get)
      as_root apt-get update
      as_root apt-get install -y make build-essential libssl-dev zlib1g-dev libbz2-dev \
        libreadline-dev libsqlite3-dev curl git libncursesw5-dev xz-utils tk-dev libxml2-dev \
        libxmlsec1-dev libffi-dev liblzma-dev ;;
    dnf|yum)
      as_root "$PKG" install -y make gcc patch zlib-devel bzip2 bzip2-devel readline-devel sqlite \
        sqlite-devel openssl-devel tk-devel libffi-devel xz-devel libuuid-devel gdbm-libs libnsl2 git curl ;;
    pacman)
      as_root pacman -S --needed --noconfirm base-devel openssl zlib xz tk git curl ;;
    zypper)
      as_root zypper install -y gcc automake bzip2 libbz2-devel xz xz-devel openssl-devel \
        ncurses-devel readline-devel zlib-devel tk-devel libffi-devel sqlite3-devel gdbm-devel make \
        findutils patch git curl ;;
    *)
      warn "no known package manager: if building Python fails, install a C compiler and the"
      warn "libraries in https://github.com/pyenv/pyenv/wiki#suggested-build-environment, then run setup.sh again." ;;
  esac
}

install_pyenv() {
  step "pyenv"
  if [ "$OS" = macos ] && [ -n "$BREW" ]; then
    run "$BREW" install pyenv
    PYENV="$("$BREW" --prefix 2>/dev/null || say /opt/homebrew)/bin/pyenv"
  else
    have curl || die "curl is needed to download pyenv; install it and run setup.sh again."
    have git || die "git is needed to download pyenv; install it and run setup.sh again."
    run_sh "curl -fsSL $PYENV_INSTALLER | bash"
    PYENV="$PYENV_ROOT/bin/pyenv"
  fi
}

install_python() {
  install_build_tools
  if [ "$NEED_PYENV" = 1 ]; then install_pyenv; fi
  step "Python $PYENV_PYTHON"
  local version
  if [ "$DRY_RUN" = 1 ] && [ ! -x "$PYENV" ]; then
    version="$PYENV_PYTHON.x"   # the newest one, once pyenv is there to ask
  else
    version="$("$PYENV" install --list | sed -n "s/^ *\($PYENV_PYTHON\.[0-9][0-9]*\) *\$/\1/p" | tail -n 1)"
    [ -n "$version" ] || die "pyenv doesn't know Python $PYENV_PYTHON; update pyenv and run setup.sh again."
  fi
  run "$PYENV" install --skip-existing "$version"
  PY="$("$PYENV" root 2>/dev/null || say "$PYENV_ROOT")/versions/$version/bin/python3"
  PY_VERSION="$version"
  PY_MANAGED=0
  say "  (Only this project uses it; your default python is unchanged.)"
}

# --- Installing pipenv -------------------------------------------------------------------

NEW_SHELL=0   # something was added to PATH for new terminals

install_pipenv() {
  step "pipenv"
  local pipx=()
  if have pipx; then
    pipx=(pipx)
  elif [ "$PY_MANAGED" = 1 ]; then
    # A system Python pip won't install into: pipx comes from the package manager.
    if [ -n "$BREW" ] && [ "$OS" = macos ]; then run "$BREW" install pipx
    else
      case "$PKG" in
        apt-get) as_root apt-get install -y pipx ;;
        dnf|yum) as_root "$PKG" install -y pipx ;;
        pacman) as_root pacman -S --needed --noconfirm python-pipx ;;
        zypper) as_root zypper install -y python3-pipx ;;
        *) die "install pipx (https://pipx.pypa.io) and run setup.sh again." ;;
      esac
    fi
    pipx=(pipx)
  else
    run "$PY" -m pip install --user --upgrade pipx
    pipx=("$PY" -m pipx)
  fi
  run "${pipx[@]}" install pipenv
  run "${pipx[@]}" ensurepath
  NEW_SHELL=1
  if [ "$DRY_RUN" = 1 ]; then
    PIPENV="pipenv"
  else
    local bin
    bin="$("${pipx[@]}" environment --value PIPX_BIN_DIR 2>/dev/null || say "$HOME/.local/bin")"
    PIPENV="$bin/pipenv"
    [ -x "$PIPENV" ] || PIPENV="$(command -v pipenv || true)"
    [ -n "$PIPENV" ] || die "pipx installed pipenv, but it can't be found; open a new terminal and run setup.sh again."
  fi
}

# --- Installing Node.js ------------------------------------------------------------------

install_nvm() {
  step "nvm"
  local profile
  profile="$(shell_profile)"
  # nvm's installer adds its setup lines to this file, but only if it exists.
  if [ ! -e "$profile" ]; then run touch "$profile"; fi
  if have curl; then
    run_sh "curl -fsSL $NVM_INSTALLER | PROFILE=\"$profile\" bash"
  elif have wget; then
    run_sh "wget -qO- $NVM_INSTALLER | PROFILE=\"$profile\" bash"
  else
    die "curl or wget is needed to download nvm; install one and run setup.sh again."
  fi
  NVM_SH="$NVM_DIR/nvm.sh"
}

install_node() {
  if [ "$NEED_NVM" = 1 ]; then install_nvm; fi
  step "Node.js (current LTS)"
  # nvm is a shell function that doesn't work under `set -u`, so it runs in its own shell.
  # shellcheck disable=SC2016  # expanded by that shell, not this one
  local script='set +u; export NVM_DIR="$1"; . "$2" && nvm install --lts >&2 && nvm alias default "lts/*" >&2 && dirname "$(nvm which default)"'
  say "  \$ nvm install --lts && nvm alias default 'lts/*'"
  if [ "$DRY_RUN" = 0 ]; then
    local bin
    bin="$(bash -c "$script" nvm "$NVM_DIR" "$NVM_SH" | tail -n 1)" || die "nvm couldn't install Node.js (see above)."
    PATH="$bin:$PATH"
    export PATH
    find_node || die "nvm installed Node.js, but $(command -v node) says $(node --version)."
  fi
  NEW_SHELL=1
}

# --- Doing it ----------------------------------------------------------------------------

if [ "$NEED_PYTHON" = 1 ]; then install_python; fi
if [ "$NEED_PIPENV" = 1 ]; then install_pipenv; fi
if [ "$NEED_NODE" = 1 ]; then install_node; fi

step "Backend dependencies (backend/)"
# Keep a working virtualenv; otherwise make one with the Python found above.
if [ "$DRY_RUN" = 0 ] && (cd "$ROOT/backend" && "$PIPENV" --venv >/dev/null 2>&1 &&
    "$PIPENV" run python -c "import sys; sys.exit(sys.version_info[:2] < ($MIN_PYTHON_TUPLE))" >/dev/null 2>&1); then
  run_sh "cd \"$ROOT/backend\" && \"$PIPENV\" install --dev"
else
  run_sh "cd \"$ROOT/backend\" && \"$PIPENV\" install --dev --python \"$PY\""
fi

step "Frontend dependencies (frontend/)"
run_sh "cd \"$ROOT/frontend\" && npm install"

# --- Next steps --------------------------------------------------------------------------

[ "$DRY_RUN" = 1 ] && exit 0
step "Done"
if [ "$NEW_SHELL" = 1 ]; then
  say "Open a new terminal first, so it finds what was just installed."
fi
cat <<'EOF'
Try it offline, on mock data (two terminals):
  cd backend && IG_MOCK_MODE=1 pipenv run uvicorn api:app --reload
  cd frontend && npm run dev -- --mock          # then open http://localhost:3000

For real searches, set up Gmail and (optionally) Firebase: see backend/README.md.
EOF
