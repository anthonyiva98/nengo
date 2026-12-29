# Sourced only by the two NengoBones actions. Capture the check commands,
# never installation, pip freeze or the runner environment. Do not propagate
# this hook into child processes. The original command keeps its exit code.
unset BASH_ENV
if [[ -f "$0" ]]; then
    if grep -Eq '^[[:space:]]*bones check --verbose[[:space:]]*$' "$0"; then
        exec > >(tee "$RUNNER_TEMP/generation.log") 2>&1
    elif grep -Eq '^[^;|&]*[/]static[.]sh script[[:space:]]*$' "$0"; then
        exec > >(tee "$RUNNER_TEMP/static.log") 2>&1
    fi
fi
