# 2. Permission is decided by code, not by the model

**Status:** accepted

**Context.** A page can persuade a model. Asking a model "is this safe?" gives the page a second
chance to persuade it.

**Decision.** A deterministic engine classifies the action, the observed target and the user's own
words. It never reads the model's reasoning. A guard on network requests is a second layer that does
not trust labels. Unknown submissions need approval.

**Consequences.** Behaviour is testable and explains itself. The patterns are English, and careful
defaults cause some extra questions, for example for a "Submit" button on a harmless form.
