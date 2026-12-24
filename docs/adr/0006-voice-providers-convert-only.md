# 6. Voice providers convert between sound and text, nothing else

**Status:** accepted

**Context.** Realtime speech models can hold a conversation and call tools by themselves. Then two
models would be deciding what the browser does.

**Decision.** Every provider only turns audio into transcripts and text into audio. One coordinator
decides, whether the words were typed or spoken.

**Consequences.** Typing and speaking behave the same, approvals cannot be bypassed by voice, and
providers can be swapped. Replies sound less spontaneous than a free-running speech model.
