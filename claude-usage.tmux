#!/usr/bin/env bash
#
# TPM entry point. Replaces the `#{claude_usage}` placeholder in your
# status-left / status-right with a call to the usage script.

CURRENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLACEHOLDER='#{claude_usage}'
SCRIPT_CALL="#(\"$CURRENT_DIR/scripts/segment.sh\")"

set_tmux_option() {
	tmux set-option -gq "$1" "$2"
}

get_tmux_option() {
	local value
	value="$(tmux show-option -gqv "$1")"
	printf '%s' "$value"
}

interpolate_option() {
	local option="$1" value
	value="$(get_tmux_option "$option")"
	set_tmux_option "$option" "${value//$PLACEHOLDER/$SCRIPT_CALL}"
}

main() {
	chmod +x "$CURRENT_DIR"/scripts/*.sh 2>/dev/null
	if [ -n "$(get_tmux_option @agent_usage_providers)" ]; then
		local python candidate
		python="$(command -v python3 2>/dev/null || true)"
		if [ -z "$python" ]; then
			for candidate in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
				[ -x "$candidate" ] && { python="$candidate"; break; }
			done
		fi
		if [ -n "$python" ]; then
			SCRIPT_CALL="#(\"$python\" \"$CURRENT_DIR/scripts/context.py\" --pane-pid #{pane_pid} --pane-tty #{pane_tty})"
		fi
	fi
	interpolate_option "status-right"
	interpolate_option "status-left"
	if [ -z "$(get_tmux_option @agent_usage_providers)" ] && [ "$(get_tmux_option @claude_usage_codex)" = on ]; then
		"$CURRENT_DIR/scripts/codex.sh" --force
	fi
	tmux refresh-client -S 2>/dev/null || true
}

main
