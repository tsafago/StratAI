#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
if [[ $(uname -sm) != 'Linux x86_64' || $EUID == 0 ]] || ! command -v apt-get >/dev/null; then
    echo "Run ./install.sh as your desktop user on x86-64 Ubuntu or Linux Mint." >&2
    exit 1
fi

missing=()
for pkg in ca-certificates curl squashfs-tools python3 python3-gi gir1.2-gtk-3.0 gir1.2-handy-1 gtk-update-icon-cache \
    gir1.2-ayatanaappindicator3-0.1 gir1.2-webkit2-4.1 librsvg2-common libsecret-tools libstdc++6 libgomp1; do
    if [[ $(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null || :) != 'install ok installed' ]]; then
        missing+=("$pkg")
    fi
done
if ((${#missing[@]})); then
    sudo apt-get update
    sudo apt-get install -y --no-install-recommends "${missing[@]}"
fi
/usr/bin/python3 -c 'import sys; sys.exit("Python 3.10 or newer required") if sys.version_info < (3,10) else None'

umask 077
root="${XDG_DATA_HOME:-$HOME/.local/share}/stratai"
mkdir -p "$root"
tmp=$(mktemp -d "$root/.install.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
fetch() {
    curl -fL --retry 3 --proto '=https' --proto-redir '=https' "$1" -o "$tmp/archive"
    echo "$2  $tmp/archive" | sha256sum -c -
}

control=strata-0.2.38
if [[ ! -x "$root/$control/bin/strata" ]]; then
    echo "Installing Strata Terminal..."
    fetch https://github.com/Niko1221/Strata/releases/download/v0.2.38/strata-control-0.1.90-linux-x86_64.tar.gz \
        811e0df9a549e74b2dcc5f3e906e72f6a3fe67b11c00a294a4c4900fd157e664
    mkdir "$tmp/control"
    tar -xzf "$tmp/archive" -C "$tmp/control"
    mv -T "$tmp/control" "$root/$control"
fi
"$root/$control/bin/strata" --version

web="$root/web-0.2.38"
if [[ ! -d "$web" ]]; then
    echo "Installing Strata Web and its project tools..."
    fetch https://github.com/Niko1221/Strata/releases/download/v0.2.38/Strata-0.2.38-linux-x86_64.AppImage \
        d4bb66ca60cc14f4697039d44df42fa4d85a85da9a80f2fcfeee2b9789241759
    # This release's SquashFS offset. Extract only the production npm app and its matched runtimes.
    unsquashfs -no-progress -offset 944632 -d "$tmp/web" "$tmp/archive" usr/lib/Strata/{host,node,harness}
    bundle="$tmp/web/usr/lib/Strata"
    "$bundle/node/node" --version
    test -s "$bundle/host/dist/index.html"
    test -s "$bundle/harness/BUNDLE.json"
    mv -T "$bundle" "$web"
fi

opencode="$root/opencode-2.6.7"
if [[ ! -x "$opencode" ]]; then
    echo "Installing OpenCode Web..."
    fetch https://github.com/anomalyco/opencode/releases/download/v2.6.7/opencode-linux-x64-baseline.tar.gz \
        528ca8f31e1260ac12e3a1898227637fec5254fd0286f0b56dbe740b8ba87217
    tar -xzf "$tmp/archive" -C "$tmp" opencode
    "$tmp/opencode" --version
    mv "$tmp/opencode" "$opencode"
fi
icons="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor"
install -d "$icons/scalable/apps"
install -m 644 icons/*.svg "$icons/scalable/apps/"
gtk-update-icon-cache --force --ignore-theme-index "$icons"
install -m 600 stratai/*.py stratai/*.mjs "$root/"
/usr/bin/python3 "$root/desktop.py"
rm -f -- "$root/harness.py"
echo "Installed. Open StratAI from the application menu to choose models and confirm access."
