#!/usr/bin/env bash
set -euo pipefail

APP_ID="io.github.f0ska.utilitytracker"
APP_NAME="Комуналка"

usage() {
    echo "Usage: $0 [gtk|qt] [--icon light|dark|auto]" >&2
    exit 2
}

MODE=""
ICON_VARIANT=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        gtk|qt)
            [[ -z "$MODE" ]] || usage
            MODE="$1"
            ;;
        --icon)
            [[ -z "$ICON_VARIANT" && $# -ge 2 ]] || usage
            case "$2" in
                light|dark|auto) ICON_VARIANT="$2" ;;
                *) usage ;;
            esac
            shift
            ;;
        *) usage ;;
    esac
    shift
done
MODE="${MODE:-gtk}"
ICON_VARIANT="${ICON_VARIANT:-light}"

if [[ "$ICON_VARIANT" == "auto" ]]; then
    preference="$(timeout --kill-after=1s 3s gdbus call --session --timeout 2 \
        --dest org.freedesktop.portal.Desktop \
        --object-path /org/freedesktop/portal/desktop \
        --method org.freedesktop.portal.Settings.Read \
        org.freedesktop.appearance color-scheme 2>/dev/null)" || preference=""
    case "$preference" in
        '(<uint32 1>,)'|'(<<uint32 1>>,)') ICON_VARIANT="dark" ;;
        *) ICON_VARIANT="light" ;;
    esac
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_PATH="${SCRIPT_DIR}/app_gtk.py"
if [[ "${MODE}" == "qt" ]]; then
    APP_PATH="${SCRIPT_DIR}/app_qt.py"
    EXEC_ARGS=" --local-database"
    CATEGORIES="Utility;Qt;"
else
    EXEC_ARGS=""
    CATEGORIES="Utility;GTK;"
fi
ICON_SOURCE="${SCRIPT_DIR}/assets/icon-${ICON_VARIANT}.svg"

DATA_HOME="${XDG_DATA_HOME:-}"
if [[ "$DATA_HOME" != /* ]]; then
    DATA_HOME="${HOME}/.local/share"
fi
APPLICATIONS_DIR="${DATA_HOME}/applications"
ICON_THEME_DIR="${DATA_HOME}/icons/hicolor"
ICON_DIR="${ICON_THEME_DIR}/scalable/apps"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"

if [[ -z "${DESKTOP_DIR}" || ! -d "${DESKTOP_DIR}" ]]; then
    DESKTOP_DIR="${HOME}/Desktop"
fi

DESKTOP_FILE="${APPLICATIONS_DIR}/${APP_ID}.desktop"
DESKTOP_SHORTCUT="${DESKTOP_DIR}/${APP_ID}.desktop"
ICON_TARGET="${ICON_DIR}/${APP_ID}.svg"

mkdir -p "${APPLICATIONS_DIR}" "${ICON_DIR}" "${DESKTOP_DIR}"

ICON_TEMP="$(mktemp "${ICON_DIR}/.${APP_ID}.XXXXXX")"
trap 'rm -f -- "$ICON_TEMP"' EXIT
install -m 0644 -- "${ICON_SOURCE}" "${ICON_TEMP}"
mv -fT -- "${ICON_TEMP}" "${ICON_TARGET}"
trap - EXIT

# Encode the iconstring before GIO decodes it and expands the standalone %i.
ICON_VALUE="${ICON_TARGET//\\/\\\\}"
ICON_VALUE="${ICON_VALUE// /\\s}"
ICON_VALUE="${ICON_VALUE//$'\n'/\\n}"
ICON_VALUE="${ICON_VALUE//$'\r'/\\r}"
ICON_VALUE="${ICON_VALUE//$'\t'/\\t}"

cat > "${DESKTOP_FILE}" <<EOF
[Desktop Entry]
Type=Application
Name=${APP_NAME}
Comment=Track utility readings, bills, payments, and tariffs
Exec=python3 "${APP_PATH}"${EXEC_ARGS} %i
Icon=${ICON_VALUE}
Terminal=false
Categories=${CATEGORIES}
StartupNotify=true
StartupWMClass=${APP_ID}
EOF

chmod 0755 "${DESKTOP_FILE}"
cp "${DESKTOP_FILE}" "${DESKTOP_SHORTCUT}"
chmod 0755 "${DESKTOP_SHORTCUT}"

if command -v gio >/dev/null 2>&1; then
    gio set "${DESKTOP_SHORTCUT}" metadata::trusted true 2>/dev/null || true
fi

if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q "${ICON_THEME_DIR}" 2>/dev/null || true
fi

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q "${APPLICATIONS_DIR}" 2>/dev/null || true
fi

echo "Installed desktop entry:"
echo "  ${DESKTOP_FILE}"
echo "Installed desktop shortcut:"
echo "  ${DESKTOP_SHORTCUT}"
