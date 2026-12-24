# 5. A deterministic rules engine stands in for the model

**Status:** accepted

**Context.** Tests and a first run should need no credentials. Recorded model answers break whenever
a prompt changes and hide faults in the surrounding code.

**Decision.** `RulesProvider` implements the model interface by parsing direct instructions. It is
the default model, the test double and the benchmark's baseline.

**Consequences.** The whole system runs offline and gives the same result every time. Results
measured with it describe the harness, not the reasoning of a language model, and every report says
so.
