# Is this event a sub-agent's own, run through the seat's hooks?  One harness marks it
# `agent_id` and `agent_type`, another `subagentType`, each with its other spelling beside it,
# and any one alone marks it, as agentkit/harness/claude.py's follow reads.  Its turn is not
# the seat's: its end is a SubagentStop, never the seat's Stop, and its prompt is not the
# owner's answer.  hooks/seat-state.sh and hooks/orchestrator-stop.sh both leave such a prompt
# or Stop alone, and agentkit/lifecycle.py `subagent` reads it the same way.
(.agent_id // .agentId // .agent_type // .agentType // .subagentType // .subagent_type)
  != null
