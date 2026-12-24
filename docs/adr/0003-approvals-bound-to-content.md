# 3. An approval covers exactly one action with exactly these values

**Status:** accepted

**Decision.** Approving stores a digest of the action, target, site and form values. The digest is
computed again right before running. Any difference, a second use, 15 minutes, a pause or a new
browser voids it.

**Consequences.** After a restart or an edit the user is asked again. That is occasionally one
question too many, and never one too few.
