# 4. SQLite by default, PostgreSQL for services, Redis only to share sessions

**Status:** accepted

**Decision.** The same schema, migrations and stores run on SQLite and PostgreSQL. Local use needs
no services. Docker uses PostgreSQL and Redis. Redis holds only what can be lost: event relay,
session leases and rate counters.

**Consequences.** `git clone` to a working agent needs no Docker. The storage tests run against both
databases. Full-text search uses FTS5 on one and `tsvector` on the other, so ranking differs a
little. Python on Windows uses an event loop that the async PostgreSQL checkpointer does not support,
so checkpoints go through its synchronous version in a thread.
