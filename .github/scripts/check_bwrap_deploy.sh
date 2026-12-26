#!/usr/bin/env bash
# check installations of UnZip + bzip2 deployed with 'eb --bwrap-deploy' from /tmp/bwrap-installpath

check() {
    local label="$1"
    shift

    echo ">>> CHECK: $label"
    echo "    command: $*"

    if "$@"; then
        echo "PASS"
        echo
        return 0
    fi

    echo "FAIL"
    echo
    return 1
}

main() {
    local failures=0
    local software="$HOME/.local/easybuild/software"
    local modules="$HOME/.local/easybuild/modules/all"

    echo "=== Host-side EasyBuild path state ==="
    find "$HOME/.local/easybuild" -maxdepth 5 -print || true
    echo

    check "UnZip module file deployed" test -f "$modules/UnZip/6.0.lua" || failures=$((failures + 1))
    check "bzip2 module file deployed" test -f "$modules/bzip2/1.0.8.lua" || failures=$((failures + 1))

    # deployed installation must work outside of bwrap namespace (unzip is linked to deployed bzip2 library)
    check "deployed bzip2 binary exists" test -x "$software/bzip2/1.0.8/bin/bzip2" || failures=$((failures + 1))
    check "deployed UnZip works" "$software/UnZip/6.0/bin/unzip" -v || failures=$((failures + 1))

    check "deployed UnZip module works" \
        bash -lc "module use $modules && module load UnZip/6.0 && test \"\$(command -v unzip)\" = $software/UnZip/6.0/bin/unzip" \
        || failures=$((failures + 1))

    check "no leftovers of deploy" test -z "$(find "$software" "$modules" -name '.*.eb-bwrap-*')" \
        || failures=$((failures + 1))

    check "bwrap_info.json removed after deploy" \
        test ! -e /tmp/bwrap-installpath/bwrap_info.json || failures=$((failures + 1))
    check "deploy log file copied to bwrap install path" \
        compgen -G "/tmp/bwrap-installpath/easybuild-deploy-*.log" || failures=$((failures + 1))

    if [[ "$failures" -ne 0 ]]; then
        echo "ERROR: $failures bwrap deploy check(s) failed"
        return 1
    fi

    echo "All bwrap deploy checks passed"
}

main "$@"
