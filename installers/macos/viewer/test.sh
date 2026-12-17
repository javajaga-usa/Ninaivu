#!/usr/bin/env bash
# The Mac Viewer's native checks (plan NIN-011), on a Mac with the Xcode
# command line tools:
#
#   bash installers/macos/viewer/test.sh
#
# Tests/main.swift: the photo store's one budget (PhotoBudget.swift).
# Tests/Store/main.swift: the store itself (ThumbStore.swift) against
# stand-in servers: cache limit, two profiles, two servers, sign-out, a fill
# called off, a listing cut short and refreshed, and a restart. No network,
# and nothing written to the person's own photo store.
# Run by Tests & Linting on Apple silicon, and by the release before the
# Viewer is packaged.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

xcrun swiftc -swift-version 5 "$here/Sources/PhotoBudget.swift" "$here/Tests/main.swift" \
    -o "$work/photo-budget-tests"
"$work/photo-budget-tests"

xcrun swiftc -swift-version 5 "$here/Sources/PhotoBudget.swift" "$here/Sources/Settings.swift" \
    "$here/Sources/ThumbStore.swift" "$here/Tests/Store/main.swift" -o "$work/photo-store-tests"
"$work/photo-store-tests"
