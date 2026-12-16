#!/bin/bash
# restart.sh: (re)start a scratch tmk in a private tmux and send the browser tab to the new token URL.
#   restart.sh [--repo DIR] [--state-dir DIR] [--ui-port PORT] [--cdp PORT] [--socket NAME] [--session NAME] [--log FILE]
# The same settings come from the env (TMK_REPO, TMK_STATE_DIR, TMK_UI_PORT, TMK_CDP, TMK_TMUX_SOCKET, TMK_TMUX_SESSION, TMK_LOG).
# Defaults: the repo this script is in, ~/.cache/tmk-dev/s1, port 8765, CDP 9333, tmux socket `tmkdev`, session `tmk`, log <state-dir>.log.
# If a tmk is already running in the session it is quit first (F10), so this is also how a fix to the host reaches the scratch tmk (code is read at start).
# It waits (30 s at most) for the old tmk to exit, then starts the new one in a new window, or in a new session when the old window was the session's only one
# and took the session and its tmux server with it.
# From a tool shell (an agent's Bash tool, a script that is cleaned up when it ends) start it with `setsid -f`: the cleanup of such a shell can kill a tmux server
# that is its child, and the tmux server this script starts is one:  setsid -f tools/tmk-drive/restart.sh --state-dir DIR --ui-port PORT ... >/dev/null 2>&1
# tmk runs with DISPLAY, WAYLAND_DISPLAY and XAUTHORITY unset, so nothing it launches can reach a real screen.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="${TMK_REPO:-$(cd "$HERE/../.." && pwd)}"
STATE="${TMK_STATE_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/tmk-dev/s1}"
PORT="${TMK_UI_PORT:-8765}"; CDP="${TMK_CDP:-9333}"
SOCK="${TMK_TMUX_SOCKET:-tmkdev}"; SESS="${TMK_TMUX_SESSION:-tmk}"; LOG="${TMK_LOG:-}"
while [ $# -gt 0 ]; do
  case "$1" in
    --repo) REPO="$2";; --state-dir) STATE="$2";; --ui-port) PORT="$2";; --cdp) CDP="$2";;
    --socket) SOCK="$2";; --session) SESS="$2";; --log) LOG="$2";;
    *) echo "unknown flag $1" >&2; exit 1;;
  esac
  shift 2
done
LOG="${LOG:-$STATE.log}"
mkdir -p "$STATE" "$(dirname "$LOG")"
CMD="env -u DISPLAY -u WAYLAND_DISPLAY -u XAUTHORITY uv run python run.py --tui --ui --ui-port $PORT --state-dir $STATE 2>&1 | tee -a $LOG"
if tmux -L "$SOCK" has-session -t "$SESS" 2>/dev/null; then
  read -r old pid < <(tmux -L "$SOCK" list-panes -s -t "$SESS" -F '#{pane_id} #{pane_pid}' | tail -1)
  tmux -L "$SOCK" send-keys -t "$old" F10
  for _ in $(seq 1 60); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done      # the pane's process ends with tmk, and its window with it
  if kill -0 "$pid" 2>/dev/null; then echo "restart.sh: the old tmk did not exit within 30 s (pane $old, pid $pid)" >&2; exit 1; fi
fi
if tmux -L "$SOCK" has-session -t "$SESS" 2>/dev/null; then      # (asked again: the old window may have been the session's last one)
  tmux -L "$SOCK" new-window -t "$SESS" -c "$REPO" "$CMD"
else
  tmux -L "$SOCK" new-session -d -s "$SESS" -c "$REPO" "$CMD"
fi
for _ in $(seq 1 60); do curl -s -o /dev/null "http://127.0.0.1:$PORT/desk/" && break; sleep 0.5; done
sleep 3      # the panel apps open on a thread after the server is up; a page loaded before that never draws them
cd "$HERE" && timeout 20 node drive.mjs nav --ui-port "$PORT" --cdp "$CDP" --log "$LOG"
