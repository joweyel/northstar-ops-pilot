#!/usr/bin/env bash
# Start the demo app and the Ticket Explorer together. Ctrl+C stops both.
cd "$(dirname "$0")/.." || exit 1

uv run --no-sync python app/explorer/server.py &
explorer=$!
trap 'kill "$explorer" 2>/dev/null' EXIT

uv run --no-sync streamlit run app/streamlit_app.py
