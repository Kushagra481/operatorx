# 1. One writer per task, and a gate that everyone respects

**Status:** accepted

**Context.** Voice, REST calls and the workflow all want to change a running task. Shared mutable
state would need locks around every step, and a "stop" could wait behind a slow model call.

**Decision.** One `TaskActor` owns the graph and is the only code that changes task state. Everyone
else posts to its `Mailbox`. Posting also closes a gate that the browser runtime checks before every
operation that can change a page.

**Consequences.** No locks on task state, and stopping does not wait for the graph. Intent is
classified in the coordinator, before the graph. The graph's `handle_voice_instruction` node applies
an instruction that has already been classified. An operation that already started is allowed to
finish, so "stop" means "nothing further", except for the emergency stop, which closes the browser.
