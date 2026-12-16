# Is this event a side chat's, beside a Codex seat's own conversation?  Then it is none of the
# seat's: hooks/seat-state.sh and hooks/orchestrator-stop.sh hear nothing of it, and
# agentkit/harness/codex.py `side` reads its own hooks' events the same way.  Codex 0.177.4
# names the rollout of each thread it keeps (`transcript_path`), and as JSON null none for an
# ephemeral side chat; a payload lacking the field, an older Codex's, is the seat's.  Only a
# Codex seat's hooks carry its launch receipt's variable, those launched long before this file
# too, whatever the config now says: Muse and Grok Build name no transcript for a seat's own
# conversation either.
($ENV.AGENTKIT_CODEX_CAPTURE // "") != "" and has("transcript_path") and .transcript_path == null
