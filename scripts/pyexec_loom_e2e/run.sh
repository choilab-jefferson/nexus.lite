#!/bin/sh
# One e2e smoke for `nexus-lite pyexec` under a real loom (nexus.lite#61): builds a scratch copy of nexus.loom, adds a
# scripted-mock engine test (two run_script calls, interpreter ["<wrapper>","pyexec"]) and runs it. Needs go and python.
# Usage: LOOM_SRC=/path/to/nexus.loom [PYTHON=python3] scripts/pyexec_loom_e2e/run.sh
# Long-running: start it detached, e.g. `xrun start pyexec-e2e -- scripts/pyexec_loom_e2e/run.sh`.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
LITE=$(cd "$HERE/../.." && pwd)
: "${LOOM_SRC:?set LOOM_SRC to a nexus.loom checkout}"
PYTHON=${PYTHON:-python3}
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir "$TMP/loom" "$TMP/bin"
(cd "$LOOM_SRC" && tar --exclude=.git -cf - .) | (cd "$TMP/loom" && tar -xf -)
cp "$HERE/pyexec_e2e_test.go.txt" "$TMP/loom/pkg/engine/pyexec_e2e_test.go"
# loom scrubs the environment, so the wrapper carries what the interpreter needs.
cat > "$TMP/bin/nexus-lite" <<WRAP
#!/bin/sh
export PYTHONPATH="$LITE" NEXUS_PYEXEC_IDLE=60
exec "$(command -v "$PYTHON")" -m nexus_lite.cli "\$@"
WRAP
chmod +x "$TMP/bin/nexus-lite"
cd "$TMP/loom"
PYEXEC_NXL="$TMP/bin/nexus-lite" go test ./pkg/engine -run TestPyexecSharesStateAcrossRunScripts -count=1 -v
