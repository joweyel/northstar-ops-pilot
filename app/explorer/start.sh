#!/usr/bin/env bash
# Start the Ticket Explorer, then open http://127.0.0.1:8765
cd "$(dirname "$0")" || exit 1
exec uv run --no-sync python server.py
