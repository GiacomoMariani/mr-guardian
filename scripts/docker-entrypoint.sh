#!/usr/bin/env bash
# Unified launcher for the MR Guardian image.
#
#   combined  (default)  Caddy on $PORT  ->  FastAPI (/api/*) + Streamlit (/)
#   api                  FastAPI only, on ${PORT:-8000}
#   dashboard            Streamlit only, on ${PORT:-8501}
#
# When started as root (e.g. Render mounts its persistent disk as root) the data
# directory is chowned and privileges are dropped to the non-root appuser via
# setpriv. When already non-root, it just runs the requested mode.
set -euo pipefail

DB_PATH="${MR_GUARDIAN_HISTORY_DB_PATH:-/data/history.sqlite}"
DATA_DIR="$(dirname "$DB_PATH")"
MODE="${1:-combined}"

# Internal ports for the combined mode (must match Caddyfile upstreams).
API_PORT=8800
DASH_PORT=8810

start_combined() {
	local pids=() status=""
	# --root-path /api tells FastAPI it's served behind Caddy's /api prefix, so
	# Swagger (/api/docs), ReDoc (/api/redoc), and openapi.json resolve correctly.
	python -m uvicorn app.api:app --host 127.0.0.1 --port "$API_PORT" --root-path /api &
	pids+=("$!")
	python -m streamlit run app/streamlit_app.py \
		--server.port="$DASH_PORT" --server.address=127.0.0.1 \
		--server.headless=true --browser.gatherUsageStats=false \
		--client.showErrorDetails=none &
	pids+=("$!")
	caddy run --config /etc/caddy/Caddyfile --adapter caddyfile &
	pids+=("$!")

	# A stop request only has to interrupt the wait below. "kill 0" here would signal
	# this shell too and re-enter the trap until bash runs out of stack.
	trap 'status=0' TERM INT
	wait -n "${pids[@]}" || status="${status:-$?}"

	# Whether we were stopped or one process died: stop the rest once, let uvicorn
	# finish the review it is running, and report why we exited.
	trap '' TERM INT
	kill -TERM "${pids[@]}" 2>/dev/null || true
	wait "${pids[@]}" || true
	exit "${status:-1}" # a server that stops by itself is a failure, even with status 0
}

# Fix disk ownership and drop privileges when running as root.
if [ "$(id -u)" = "0" ]; then
	mkdir -p "$DATA_DIR"
	chown -R appuser:appuser "$DATA_DIR" 2>/dev/null || true
	exec setpriv --reuid appuser --regid appuser --init-groups -- "$0" "$@"
fi

case "$MODE" in
	combined)
		start_combined
		;;
	api)
		exec python -m uvicorn app.api:app --host 0.0.0.0 --port "${PORT:-8000}"
		;;
	dashboard)
		exec python -m streamlit run app/streamlit_app.py \
			--server.port="${PORT:-8501}" --server.address=0.0.0.0 \
			--server.headless=true --browser.gatherUsageStats=false \
			--client.showErrorDetails=none
		;;
	*)
		exec "$@"
		;;
esac
