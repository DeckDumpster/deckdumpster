# shellcheck shell=bash
# The host guard for the installers (sp-9qmwuq, law-no-product-service-runs-on-the-spira-host).
# Sourced by setup.sh and deploy.sh; defines mtgc_require_install_host <instance>.
#
# deckdumpster installs only on the host declared in deploy/prod-host, or on an
# ephemeral CI runner that claims itself: ci.yml's gate job sets MTGC_CI_RUNNER to the
# runner's own name, and it must equal $RUNNER_NAME. A claim never admits `prod`.
# It reads the real `hostname`; there is no override variable (tests stub `hostname`).

mtgc_require_install_host() {
    local instance="$1" lib_dir prod_file declared this_host
    lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    prod_file="$lib_dir/prod-host"
    declared=""
    if [ -f "$prod_file" ]; then
        declared="$(tr -d '[:space:]' < "$prod_file")"
    fi
    if [ -z "$declared" ]; then
        echo "refusing to install mtgc-${instance}: deploy/prod-host is missing or empty, so deckdumpster's production host is undeclared" >&2
        exit 1
    fi
    this_host="$(hostname)"
    if [ "$this_host" = "$declared" ]; then
        return 0
    fi
    if [ -n "${MTGC_CI_RUNNER:-}" ] && [ "${MTGC_CI_RUNNER}" = "${RUNNER_NAME:-}" ] && [ "$instance" != "prod" ]; then
        return 0
    fi
    echo "refusing to install mtgc-${instance} on '${this_host}': deckdumpster installs only on '${declared}' (deploy/prod-host) or a CI runner whose ci.yml gate job sets MTGC_CI_RUNNER=\$RUNNER_NAME; to check a deploy-script change run tests/test_deploy_*.py (testenv --suites unit)" >&2
    exit 1
}
