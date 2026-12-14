#!/usr/bin/env bash
# Builds tmk's desktop (tmk/web/desk/) from unkernel's page at the commit in PIN, with the overlay beside it. Needs git, node and npm.
# Nothing of theirs is edited, and nothing of theirs runs but the bundler: the install has its scripts off, from their lock file as it is.
#   desktop/build.sh            build into tmk/web/desk/ and note what was built in desktop/BUILT
# The cache (their source, the installed packages, the build) is $TMK_DESK_CACHE, by default ~/.cache/tmk-os-desk.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
repo=$(dirname "$here")
. "$here/PIN"
cache=${TMK_DESK_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/tmk-os-desk}
src=$cache/unkernel
mkdir -p "$cache"

# 1. Their source at the pin: fetched by commit, and checked against the tree hash.
if [ "$(git -C "$src" rev-parse HEAD 2>/dev/null)" != "$commit" ]; then
  rm -rf "$src" && mkdir "$src" && git -C "$src" init -q
  git -C "$src" fetch -q --depth 1 "$url" "$commit"
  git -C "$src" checkout -q --detach FETCH_HEAD
fi
[ "$(git -C "$src" rev-parse HEAD)" = "$commit" ] && [ "$(git -C "$src" rev-parse 'HEAD^{tree}')" = "$tree" ] || { echo "the fetched source is not the pin" >&2; exit 1; }

# 2. pnpm, the version their lock file names, and only if it is the package that lock file hashed.
npm install --prefix "$cache/tools" "pnpm@$pnpm" --ignore-scripts --no-audit --no-fund >/dev/null
want=$(grep -A1 "^  pnpm@$pnpm:" "$src/pnpm-lock.yaml" | sed -n 's/.*integrity: \([^,}]*\).*/\1/p')
got=$(node -p "require('$cache/tools/package-lock.json').packages['node_modules/pnpm'].integrity")
[ -n "$want" ] && [ "$want" = "$got" ] || { echo "pnpm $pnpm is not the package their lock file names" >&2; exit 1; }

# 3. Their packages, as their lock file has them, with no install script run.
(cd "$src" && npm_config_manage_package_manager_versions=false "$cache/tools/node_modules/.bin/pnpm" install \
  --frozen-lockfile --ignore-scripts --filter unkernel-web --store-dir "$cache/store")

# 4. The overlay goes in beside their files (web/tmk/), and the bundler swaps a few of their modules for ours.
rm -rf "$src/web/tmk" "$cache/out" && cp -r "$here/overlay" "$src/web/tmk"
(cd "$src/web" && TMK_WEB="$repo/tmk/web" TMK_OUT="$cache/out" nice node_modules/.bin/vite build --config tmk/vite.config.ts --logLevel warn)
git -C "$src" diff --quiet || { echo "a file of theirs changed" >&2; exit 1; }
[ -z "$(find "$cache/out" -name '*.map')" ] || { echo "the build has source maps" >&2; exit 1; }

# 5. Into the repo, with a note of what it was built from (tests/test_desk_build.py compares it).
rm -rf "$repo/tmk/web/desk" && cp -r "$cache/out" "$repo/tmk/web/desk"
(cd "$here" && find overlay PIN build.sh -type f | LC_ALL=C sort | xargs sha256sum | sha256sum | cut -d' ' -f1) > "$here/BUILT"
echo "built tmk/web/desk: $(du -sk "$repo/tmk/web/desk" | cut -f1) KB, from $commit"
