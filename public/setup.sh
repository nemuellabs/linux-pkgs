#!/bin/sh
set -eu

REPO_NAME="nemuel-labs"
BASE_URL="https://linux-pkgs.nemuellabs.com"
KEY_URL="${BASE_URL}/KEY.gpg"
APT_CODENAME="stable"   # Keep in sync with manifest["apt"]["codename"]
APT_COMPONENT="main"    # Keep in sync with manifest["apt"]["components"]

if [ "$(id -u)" -ne 0 ]; then
    echo "Error: please run this script as root (e.g. curl -fsSL ${BASE_URL}/setup.sh | sudo sh)" >&2
    exit 1
fi

download() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL "$1" -o "$2"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO "$2" "$1"
    else
        echo "Error: neither curl nor wget is installed." >&2
        exit 1
    fi
}

setup_apt() {
    if ! command -v gpg >/dev/null 2>&1; then
        echo "Error: gpg is required to install the repository keyring." >&2
        exit 1
    fi

    KEYRING="/etc/apt/keyrings/${REPO_NAME}.gpg"
    LIST_FILE="/etc/apt/sources.list.d/${REPO_NAME}.list"
    TMP_KEY="$(mktemp)"
    trap 'rm -f "$TMP_KEY"' EXIT

    echo "[${REPO_NAME}] Installing GPG key to ${KEYRING}..."
    mkdir -p /etc/apt/keyrings
    download "$KEY_URL" "$TMP_KEY"
    gpg --dearmor --yes -o "$KEYRING" "$TMP_KEY"
    chmod 644 "$KEYRING"

    echo "[${REPO_NAME}] Configuring APT source in ${LIST_FILE}..."
    cat > "$LIST_FILE" <<EOF
deb [signed-by=${KEYRING}] ${BASE_URL}/apt ${APT_CODENAME} ${APT_COMPONENT}
EOF

    echo "[${REPO_NAME}] Updating APT package index..."
    apt-get update
    echo "[${REPO_NAME}] Done. Install packages with: sudo apt install <package>"
}

setup_yum_repo() {
    PKG_MGR="$1"
    REPO_FILE="/etc/yum.repos.d/${REPO_NAME}.repo"

    echo "[${REPO_NAME}] Importing GPG key..."
    rpm --import "$KEY_URL"

    echo "[${REPO_NAME}] Configuring ${PKG_MGR} repository in ${REPO_FILE}..."
    cat > "$REPO_FILE" <<EOF
[${REPO_NAME}]
name=Nemuel Labs Linux Packages
baseurl=${BASE_URL}/rpm
enabled=1
gpgcheck=1
gpgkey=${KEY_URL}
EOF

    echo "[${REPO_NAME}] Refreshing metadata via ${PKG_MGR}..."
    case "$PKG_MGR" in
        dnf) "$PKG_MGR" makecache --repo="${REPO_NAME}" ;;
        yum|microdnf) "$PKG_MGR" makecache ;;
    esac
    echo "[${REPO_NAME}] Done. Install packages with: sudo ${PKG_MGR} install <package>"
}

setup_zypper() {
    REPO_FILE="/etc/zypp/repos.d/${REPO_NAME}.repo"

    echo "[${REPO_NAME}] Importing GPG key..."
    rpm --import "$KEY_URL"

    echo "[${REPO_NAME}] Configuring zypper repository in ${REPO_FILE}..."
    cat > "$REPO_FILE" <<EOF
[${REPO_NAME}]
name=Nemuel Labs Linux Packages
baseurl=${BASE_URL}/rpm
enabled=1
autorefresh=1
gpgcheck=1
pkg_gpgcheck=1
gpgkey=${KEY_URL}
EOF

    echo "[${REPO_NAME}] Refreshing zypper metadata..."
    zypper --gpg-auto-import-keys refresh "${REPO_NAME}"
    echo "[${REPO_NAME}] Done. Install packages with: sudo zypper install <package>"
}

if command -v apt-get >/dev/null 2>&1; then
    setup_apt
elif command -v dnf >/dev/null 2>&1; then
    setup_yum_repo dnf
elif command -v yum >/dev/null 2>&1; then
    setup_yum_repo yum
elif command -v microdnf >/dev/null 2>&1; then
    setup_yum_repo microdnf
elif command -v zypper >/dev/null 2>&1; then
    setup_zypper
else
    echo "Error: unsupported package manager. Supported: apt, dnf, yum, microdnf, zypper." >&2
    exit 1
fi
