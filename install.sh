#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
if [[ $(uname -sm) != 'Linux x86_64' || $EUID == 0 ]] || ! command -v apt-get >/dev/null; then
    echo "Run ./install.sh as your desktop user on x86-64 Ubuntu or Linux Mint." >&2
    exit 1
fi

missing=()
for pkg in ca-certificates curl xz-utils python3 python3-gi gir1.2-gtk-3.0 gir1.2-handy-1 \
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

node="$root/node-24.22.3"
if [[ -x "$node/bin/node" ]]; then
    export PATH="$node/bin:$PATH"
elif ! command -v npm >/dev/null || ! node -e '
    const [a,b,c] = process.versions.node.split(".").map(Number);
    process.exit((a===24 && (b>22 || b===22 && c>=3)) || a>26 || (a===26 && (b>13 || b===13 && c>=1)) ? 0 : 1)' 2>/dev/null; then
    echo "Installing private Node.js..."
    fetch https://nodejs.org/dist/v24.22.3/node-v24.22.3-linux-x64.tar.xz \
        4f2b175a6d53a5c617a80dba2676238a0688cef28c6da4eba35c7d844e66fcfb
    mkdir "$tmp/node"
    tar -xJf "$tmp/archive" --strip-components=1 -C "$tmp/node"
    mv -T "$tmp/node" "$node"
    export PATH="$node/bin:$PATH"
fi
ln -sfn "$(command -v node)" "$root/node"
if ! cmp -s package-lock.json "$root/harness/package-lock.json" || [[ ! -x "$root/harness/node_modules/.bin/dsh" ]]; then
    echo "Installing DeepSeek Harness..."
    mkdir "$tmp/harness"
    cp package*.json "$tmp/harness/"
    npm ci --prefix "$tmp/harness" --ignore-scripts --no-audit --no-fund
    "$tmp/harness/node_modules/.bin/dsh" --version
    if [[ -d "$root/harness" ]]; then mv "$root/harness" "$tmp/old"; fi
    mv "$tmp/harness" "$root/harness"
fi
install -m 600 stratai/*.py "$root/"
/usr/bin/python3 "$root/desktop.py"
echo "Installed. Open StratAI from the application menu to choose models and confirm access."
