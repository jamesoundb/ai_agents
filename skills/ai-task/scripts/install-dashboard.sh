#!/usr/bin/env bash
# install-dashboard.sh — install or uninstall the ai-task-dashboard Go application.
#
#   ./install-dashboard.sh                          # download release binary or build from GitLab
#   ./install-dashboard.sh --from ~/ai-task-dashboard
#   ./install-dashboard.sh --no-desktop             # install binary only (skip icon & launcher)
#   ./install-dashboard.sh --uninstall              # remove binary, launcher, icon & desktop entry
#
# Options:
#   --from DIR       install from a local checkout (builds with `go build`, or uses prebuilt binary)
#   --repo URL       git repository URL (default: sibling ai-task-dashboard repo derived from this
#                    checkout's origin remote, or https://gitlab.com/jamesoundb/ai-task-dashboard.git;
#                    env: AI_TASK_DASHBOARD_REPO)
#   --version TAG    release tag or git ref to install (default: latest, env: AI_TASK_DASHBOARD_VERSION)
#   --bin-dir DIR    target directory for the binary (default: ~/.local/bin,
#                    env: AI_TASK_DASHBOARD_BIN_DIR)
#   --no-desktop     skip desktop launcher and icon installation (Linux .desktop / macOS .app)
#   --uninstall      remove installed binary, launcher, icon, and desktop entry
#   --force          overwrite existing files without prompting
#   -h, --help       show this help
#
# Private GitLab repos: set GITLAB_TOKEN (or GL_TOKEN) or sign in with `glab` to download
# release binaries; otherwise falls back to `git clone` + `go build`.
set -euo pipefail

BINARY="ai-task-dashboard"
APP_NAME="AI Task Dashboard"
DEFAULT_REPO="https://gitlab.com/jamesoundb/ai-task-dashboard.git"

# Derive the sibling ai-task-dashboard URL from this checkout's origin remote (same host and group)
# so corporate mirrors/forks pull from their own GitLab group automatically.
derive_sibling_repo() {
  local script_dir origin prefix
  script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
  command -v git >/dev/null 2>&1 || return 1
  origin="$(git -C "$script_dir" remote get-url origin 2>/dev/null || true)"
  [ -n "$origin" ] || return 1
  origin="${origin%/}"
  origin="${origin%.git}"
  case "$origin" in
    https://*/*/*|http://*/*/*|ssh://*/*/*)
      prefix="${origin%/*}"
      printf '%s/%s.git\n' "$prefix" "$BINARY"
      return 0 ;;
    *@*:*/*)
      prefix="${origin%/*}"
      printf '%s/%s.git\n' "$prefix" "$BINARY"
      return 0 ;;
  esac
  return 1
}

REPO_URL="${AI_TASK_DASHBOARD_REPO:-}"
REPO_EXPLICIT=0
[ -n "$REPO_URL" ] && REPO_EXPLICIT=1
VERSION="${AI_TASK_DASHBOARD_VERSION:-latest}"
BIN_DIR="${AI_TASK_DASHBOARD_BIN_DIR:-$HOME/.local/bin}"
FROM_DIR=""
NO_DESKTOP=0
UNINSTALL=0
FORCE=0

usage() {
  awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "$0"
  exit "${1:-0}"
}

log() { printf '  %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
tilde() {
  case "$1" in
    "$HOME"/*) printf '~%s\n' "${1#"$HOME"}" ;;
    *) printf '%s\n' "$1" ;;
  esac
}

while [ $# -gt 0 ]; do
  case "$1" in
    --from)
      [ $# -ge 2 ] || die "--from requires a directory"
      FROM_DIR="$2"; shift 2 ;;
    --repo)
      [ $# -ge 2 ] || die "--repo requires a URL"
      REPO_URL="$2"; REPO_EXPLICIT=1; shift 2 ;;
    --version)
      [ $# -ge 2 ] || die "--version requires a tag or ref"
      VERSION="$2"; shift 2 ;;
    --bin-dir)
      [ $# -ge 2 ] || die "--bin-dir requires a directory"
      BIN_DIR="$2"; shift 2 ;;
    --no-desktop) NO_DESKTOP=1; shift ;;
    --uninstall)  UNINSTALL=1; shift ;;
    --force)      FORCE=1; shift ;;
    -h|--help)    usage 0 ;;
    *) printf 'unknown option: %s\n' "$1" >&2; usage 1 ;;
  esac
done

if [ "$REPO_EXPLICIT" = 0 ]; then
  REPO_URL="$(derive_sibling_repo || printf '%s\n' "$DEFAULT_REPO")"
fi

detect_os() {
  local raw
  raw="${AI_TASK_DASHBOARD_OS:-$(uname -s | tr '[:upper:]' '[:lower:]')}"
  case "$raw" in
    linux|darwin) printf '%s\n' "$raw" ;;
    *) die "unsupported OS '$raw' (expected linux or darwin)" ;;
  esac
}

detect_arch() {
  local raw
  raw="${AI_TASK_DASHBOARD_ARCH:-$(uname -m)}"
  case "$raw" in
    x86_64|amd64) printf 'amd64\n' ;;
    arm64|aarch64) printf 'arm64\n' ;;
    *) die "unsupported architecture '$raw' (expected amd64 or arm64)" ;;
  esac
}

OS="$(detect_os)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
APPS_DIR="$DATA_HOME/applications"
ICON_BASE="$DATA_HOME/icons/hicolor"
ICON_SVG="$ICON_BASE/scalable/apps/${BINARY}.svg"
DESKTOP_FILE="$APPS_DIR/${BINARY}.desktop"
MACOS_APP="$HOME/Applications/${APP_NAME}.app"
LAUNCHER_DST="$BIN_DIR/${BINARY}-launch.sh"
BIN_DST="$BIN_DIR/${BINARY}"

remove_if_exists() {
  local p="$1"
  if [ -e "$p" ] || [ -L "$p" ]; then
    rm -rf "$p"
    log "removed $(tilde "$p")"
    REMOVED=1
  fi
}

do_uninstall() {
  echo "[ai-task-dashboard] uninstall"
  REMOVED=0
  remove_if_exists "$BIN_DST"
  remove_if_exists "$LAUNCHER_DST"
  remove_if_exists "$DESKTOP_FILE"
  remove_if_exists "$ICON_SVG"
  local sz
  for sz in 128 256 512; do
    remove_if_exists "$ICON_BASE/${sz}x${sz}/apps/${BINARY}.png"
  done
  remove_if_exists "$MACOS_APP"
  if [ "$OS" = linux ] && [ -d "$APPS_DIR" ] && command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
  fi
  if [ "$REMOVED" = 0 ]; then
    log "nothing installed to remove"
  fi
  echo "done (uninstall ai-task-dashboard)"
}

if [ "$UNINSTALL" = 1 ]; then
  do_uninstall
  exit 0
fi

TMP_WORK="$(mktemp -d "${TMPDIR:-/tmp}/ai-task-dashboard.XXXXXX")"
cleanup() { rm -rf "$TMP_WORK"; }
trap cleanup EXIT

verify_sha256() {
  local sums_file="$1" asset="$2" dir="$3" expected
  expected="$(awk -v f="$asset" '$2 == f || $2 == ("*" f) { print $1 "  " f; exit }' "$sums_file")"
  [ -n "$expected" ] || return 1
  if command -v sha256sum >/dev/null 2>&1; then
    (cd "$dir" && printf '%s\n' "$expected" | sha256sum -c - >/dev/null 2>&1)
  elif command -v shasum >/dev/null 2>&1; then
    (cd "$dir" && printf '%s\n' "$expected" | shasum -a 256 -c - >/dev/null 2>&1)
  else
    return 0
  fi
}

# Fetch a GitLab API path (relative to /api/v4/) to stdout or a file.
# Uses GITLAB_TOKEN/GL_TOKEN via curl stdin config (-K -, never in argv), else unauthenticated
# curl with a fallback to `glab api` for private repos when glab is signed in.
gitlab_api_get() {
  local base_url="$1" api_host="$2" api_path="$3" timeout="$4" out_file="${5:-}"
  local url="${base_url}/api/v4/${api_path}"
  local token="${GITLAB_TOKEN:-${GL_TOKEN:-}}"
  local curl_args=(-fsSL --connect-timeout 5 --max-time "$timeout")
  [ -n "$out_file" ] && curl_args+=(-o "$out_file")

  if [ -n "$token" ]; then
    command -v curl >/dev/null 2>&1 || return 1
    printf 'header = "PRIVATE-TOKEN: %s"\n' "$token" \
      | curl -K - ${curl_args[@]+"${curl_args[@]}"} "$url" 2>/dev/null
    return $?
  fi

  if command -v curl >/dev/null 2>&1; then
    if curl ${curl_args[@]+"${curl_args[@]}"} "$url" 2>/dev/null; then
      return 0
    fi
  fi

  if command -v glab >/dev/null 2>&1; then
    if [ -n "$out_file" ]; then
      glab api --hostname "$api_host" "$api_path" >"$out_file" 2>/dev/null && [ -s "$out_file" ] && return 0
      rm -f "$out_file"
      return 1
    else
      glab api --hostname "$api_host" "$api_path" 2>/dev/null
      return $?
    fi
  fi
  return 1
}

# Attempt to download a published GitLab Release / generic package binary.
# Returns 0 on success (binary placed at $TMP_WORK/$BINARY), 1 to fall back to git+go build.
try_download_release() {
  local arch="$1" scheme host api_host proj enc_proj tag pkg_path asset out sums stripped
  case "$REPO_URL" in
    https://*/*/*)
      scheme="https"
      stripped="${REPO_URL#https://}"
      host="${stripped%%/*}"
      host="${host#*@}"
      api_host="${host%%:*}"
      proj="${stripped#*/}" ;;
    http://*/*/*)
      scheme="http"
      stripped="${REPO_URL#http://}"
      host="${stripped%%/*}"
      host="${host#*@}"
      api_host="${host%%:*}"
      proj="${stripped#*/}" ;;
    ssh://*/*/*)
      scheme="https"
      stripped="${REPO_URL#ssh://}"
      host="${stripped%%/*}"
      host="${host#*@}"
      host="${host%%:*}"
      api_host="$host"
      proj="${stripped#*/}" ;;
    *@*:*/*)
      scheme="https"
      host="${REPO_URL%%:*}"
      host="${host#*@}"
      api_host="$host"
      proj="${REPO_URL#*:}" ;;
    *) return 1 ;;
  esac
  proj="${proj%/}"
  proj="${proj%.git}"
  [ -n "$host" ] && [ -n "$proj" ] || return 1
  local base_url="${scheme}://${host}"
  enc_proj="$(printf '%s' "$proj" | sed 's|/|%2F|g')"

  tag="$VERSION"
  if [ "$tag" = "latest" ]; then
    # Resolve latest release tag from GitLab API; fail fast if private/unpublished.
    local rel_json
    rel_json="$(gitlab_api_get "$base_url" "$api_host" "projects/${enc_proj}/releases/permalink/latest" 15)" || return 1
    tag="$(printf '%s' "$rel_json" | sed -n 's/.*"tag_name":"\([^"]*\)".*/\1/p' | head -n 1)"
    [ -n "$tag" ] || return 1
  fi

  asset="${BINARY}-${OS}-${arch}"
  pkg_path="projects/${enc_proj}/packages/generic/${BINARY}/${tag}"
  out="$TMP_WORK/$asset"
  sums="$TMP_WORK/SHA256SUMS"

  gitlab_api_get "$base_url" "$api_host" "${pkg_path}/${asset}" 60 "$out" || return 1
  if gitlab_api_get "$base_url" "$api_host" "${pkg_path}/SHA256SUMS" 15 "$sums"; then
    verify_sha256 "$sums" "$asset" "$TMP_WORK" || {
      log "warn   SHA256 verification failed for ${asset}; falling back to source build"
      rm -f "$out" "$sums"
      return 1
    }
    log "verify SHA256SUMS ok (${asset} ${tag})"
  fi
  chmod 0755 "$out"
  mv "$out" "$TMP_WORK/$BINARY"
  log "fetch  ${asset} (${tag}) from ${base_url}"
  return 0
}

build_from_dir() {
  local src="$1"
  if [ -f "$src/go.mod" ] && command -v go >/dev/null 2>&1; then
    local ver commit ldflags
    ver="$(git -C "$src" describe --tags --always --dirty 2>/dev/null || echo dev)"
    commit="$(git -C "$src" rev-parse --short HEAD 2>/dev/null || echo none)"
    ldflags="-s -w -X main.version=${ver} -X main.commit=${commit}"
    (cd "$src" && CGO_ENABLED=0 go build -trimpath -buildvcs=false -ldflags="$ldflags" -o "$TMP_WORK/$BINARY" .)
    log "build  go build from $(tilde "$src") (${ver})"
    return 0
  fi
  if [ -f "$src/$BINARY" ] && [ -x "$src/$BINARY" ]; then
    cp "$src/$BINARY" "$TMP_WORK/$BINARY"
    chmod 0755 "$TMP_WORK/$BINARY"
    log "copy   prebuilt binary from $(tilde "$src/$BINARY")"
    return 0
  fi
  if [ -f "$src/go.mod" ]; then
    die "go is required to build from $src (install Go 1.22+ or provide a prebuilt $BINARY binary)"
  fi
  die "neither go.mod nor executable $BINARY found in $src"
}

write_fallback_launcher() {
  local dst="$1"
  cat > "$dst" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -x "$APP_DIR/ai-task-dashboard" ]; then
  BIN="$APP_DIR/ai-task-dashboard"
elif [ -x "$HOME/.local/bin/ai-task-dashboard" ]; then
  BIN="$HOME/.local/bin/ai-task-dashboard"
else
  BIN="$(command -v ai-task-dashboard)"
fi

PORT="${AI_TASK_DASHBOARD_PORT:-${PORT:-8095}}"
URL="http://127.0.0.1:${PORT}"

if [ "$(uname -s)" = "Darwin" ]; then
  LOG_DIR="$HOME/Library/Logs/ai-task-dashboard"
else
  LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/ai-task-dashboard"
fi
mkdir -p "$LOG_DIR"
chmod 0700 "$LOG_DIR"
LOG_FILE="$LOG_DIR/ai-task-dashboard.log"

is_ready() {
  curl -sf --max-time 1 "${URL}/api/health" >/dev/null 2>&1
}

if ! is_ready; then
  (
    umask 077
    nohup "$BIN" serve -addr "127.0.0.1:${PORT}" >"$LOG_FILE" 2>&1 &
  )
  i=0
  while [ "$i" -lt 25 ]; do
    is_ready && break
    sleep 0.2
    i=$((i + 1))
  done
fi

if [ "$(uname -s)" = "Darwin" ]; then
  if [ -d "/Applications/Google Chrome.app" ]; then
    CHROME_PROFILE="$HOME/Library/Application Support/ai-task-dashboard/chrome-profile"
    mkdir -p "$CHROME_PROFILE"
    chmod 0700 "$CHROME_PROFILE"
    exec open -na "Google Chrome" --args \
      --app="$URL" \
      --user-data-dir="$CHROME_PROFILE" \
      --use-mock-keychain \
      --no-first-run \
      --no-default-browser-check
  else
    exec open "$URL"
  fi
elif command -v google-chrome >/dev/null 2>&1 || command -v chromium >/dev/null 2>&1 || command -v chromium-browser >/dev/null 2>&1; then
  CHROME_PROFILE="$LOG_DIR/chrome-profile"
  mkdir -p "$CHROME_PROFILE"
  chmod 0700 "$CHROME_PROFILE"
  if command -v google-chrome >/dev/null 2>&1; then
    CHROME_BIN="google-chrome"
  elif command -v chromium >/dev/null 2>&1; then
    CHROME_BIN="chromium"
  else
    CHROME_BIN="chromium-browser"
  fi
  exec "$CHROME_BIN" \
    --user-data-dir="$CHROME_PROFILE" \
    --profile-directory=ai-task-dashboard \
    --class=ai-task-dashboard \
    --no-first-run \
    --no-default-browser-check \
    --app="$URL"
else
  exec xdg-open "$URL"
fi
EOF
  chmod 0755 "$dst"
}

write_fallback_svg() {
  local dst="$1"
  cat > "$dst" <<'EOF'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0f172a"/>
      <stop offset="100%" stop-color="#1e293b"/>
    </linearGradient>
    <linearGradient id="acc" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#38bdf8"/>
      <stop offset="100%" stop-color="#6366f1"/>
    </linearGradient>
  </defs>
  <rect width="128" height="128" rx="28" fill="url(#bg)"/>
  <rect x="22" y="26" width="84" height="18" rx="6" fill="url(#acc)"/>
  <rect x="22" y="55" width="54" height="16" rx="5" fill="#38bdf8" opacity="0.85"/>
  <rect x="22" y="82" width="70" height="16" rx="5" fill="#818cf8" opacity="0.85"/>
  <circle cx="96" cy="63" r="9" fill="#22c55e"/>
</svg>
EOF
}

install_desktop() {
  local src="$1"
  mkdir -p "$BIN_DIR"
  if [ -n "$src" ] && [ -f "$src/${BINARY}-launch.sh" ]; then
    install -m 0755 "$src/${BINARY}-launch.sh" "$LAUNCHER_DST"
  else
    write_fallback_launcher "$LAUNCHER_DST"
  fi
  log "launch $(tilde "$LAUNCHER_DST")"

  if [ "$OS" = linux ]; then
    mkdir -p "$APPS_DIR" "$(dirname "$ICON_SVG")"
    if [ -n "$src" ] && [ -f "$src/assets/${BINARY}.svg" ]; then
      cp "$src/assets/${BINARY}.svg" "$ICON_SVG"
    else
      write_fallback_svg "$ICON_SVG"
    fi
    log "icon   $(tilde "$ICON_SVG")"

    local sz
    for sz in 128 256 512; do
      if [ -n "$src" ] && [ -f "$src/assets/${BINARY}-${sz}.png" ]; then
        mkdir -p "$ICON_BASE/${sz}x${sz}/apps"
        cp "$src/assets/${BINARY}-${sz}.png" "$ICON_BASE/${sz}x${sz}/apps/${BINARY}.png"
      fi
    done

    cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=${APP_NAME}
Comment=Lightweight dashboard for open and closed ai-task workspaces
Exec=${LAUNCHER_DST}
Icon=${ICON_SVG}
Terminal=false
Categories=Development;
StartupNotify=true
StartupWMClass=chrome-127.0.0.1__-ai-task-dashboard
EOF
    log "entry  $(tilde "$DESKTOP_FILE")"
    if command -v update-desktop-database >/dev/null 2>&1; then
      update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
      gtk-update-icon-cache -q -t "$ICON_BASE" >/dev/null 2>&1 || true
    fi
  elif [ "$OS" = darwin ]; then
    mkdir -p "$MACOS_APP/Contents/MacOS" "$MACOS_APP/Contents/Resources"
    cat > "$MACOS_APP/Contents/MacOS/${APP_NAME}" <<EOF
#!/usr/bin/env bash
exec "${LAUNCHER_DST}"
EOF
    chmod 0755 "$MACOS_APP/Contents/MacOS/${APP_NAME}"
    local icon_plist=""
    if [ -n "$src" ] && [ -f "$src/assets/${BINARY}.icns" ]; then
      cp "$src/assets/${BINARY}.icns" "$MACOS_APP/Contents/Resources/${BINARY}.icns"
      icon_plist="<key>CFBundleIconFile</key><string>${BINARY}.icns</string>"
    fi
    cat > "$MACOS_APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>CFBundleExecutable</key><string>${APP_NAME}</string><key>CFBundleIdentifier</key><string>local.${BINARY}</string><key>CFBundleName</key><string>${APP_NAME}</string><key>CFBundlePackageType</key><string>APPL</string>${icon_plist}</dict></plist>
EOF
    log "app    $(tilde "$MACOS_APP")"
  fi
}

echo "[ai-task-dashboard] install (os=$OS)"
SRC_DIR=""

if [ -n "$FROM_DIR" ]; then
  [ -d "$FROM_DIR" ] || die "--from: directory not found: $FROM_DIR"
  SRC_DIR="$(cd "$FROM_DIR" && pwd)"
  build_from_dir "$SRC_DIR"
else
  ARCH="$(detect_arch)"
  if ! try_download_release "$ARCH"; then
    command -v git >/dev/null 2>&1 || die "git is required to clone $REPO_URL (no release binary was downloadable)"
    command -v go >/dev/null 2>&1 || die "go is required to build $BINARY from source (no release binary was downloadable)"
    SRC_DIR="$TMP_WORK/src"
    if [ "$VERSION" != "latest" ]; then
      git clone --quiet --depth 1 --branch "$VERSION" "$REPO_URL" "$SRC_DIR" \
        || die "failed to clone $REPO_URL at $VERSION"
    else
      git clone --quiet --depth 1 "$REPO_URL" "$SRC_DIR" \
        || die "failed to clone $REPO_URL"
    fi
    build_from_dir "$SRC_DIR"
  fi
fi

mkdir -p "$BIN_DIR"
if [ -e "$BIN_DST" ] && [ "$FORCE" = 0 ]; then
  log "update $(tilde "$BIN_DST")"
fi
install -m 0755 "$TMP_WORK/$BINARY" "$BIN_DST"
log "bin    $(tilde "$BIN_DST")"

if [ "$NO_DESKTOP" = 0 ]; then
  install_desktop "$SRC_DIR"
else
  log "skip   desktop launcher and icon (--no-desktop)"
fi

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *)
    log "note   $(tilde "$BIN_DIR") is not on your PATH. Add this line to ~/.zshrc (macOS) or ~/.bashrc"
    log "       (Linux), then open a new terminal:  export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
esac

echo "done (ai-task-dashboard)"
