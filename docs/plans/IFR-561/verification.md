# IFR-561 implementation verification

## PR #2 second-review verification, December 7, 2026

Validated the feedback fixes with the existing lifecycle runners and their
pinned environment (Python 3.14.2, Django 5.2.9, PyMongo 4.15.5). No consuming
application or deployed service was changed.

- Atomic state is recovered before Django enters a new block after close/fork;
  the first operation can be inside `atomic()`, without an intervening query.
- Raw-client access after close inside an active block raises `ProgrammingError`.
  The real-database regression confirms the aborted write does not persist and
  the next atomic block commits normally.
- The PID-aware atomic-state property resets inherited handles before Django
  exits blocks, so a no-query child also unwinds safely. Probes cover both this
  path and repeated child queries while inherited blocks remain open.
- URI/keyword read preferences preserve PyMongo's merge and precedence rules,
  including host lists, semicolon URI separators and mixed-case keyword names.
  Keyword-only aliases still share pools while retaining handle-level routing.
- Invalid tuple modes raise `ImproperlyConfigured`, combination errors retain
  PyMongo's reason, each validator has its own error boundary, unsupported
  options name the alias, and PID reset is named `_reset_after_fork`.
  The redundant reset in transaction finalization was removed: public
  commit/rollback inspect atomic state, savepoint methods ensure connection,
  and close explicitly resets before cleanup.

Results:

- Existing focused runner command: **33 tests pass in normal order and 33 in
  reverse order**, including fresh-interpreter real-fork/gevent probes.
- Existing replica-set runner: **12 tests pass** against a disposable MongoDB
  6.0 primary/secondary set, `mongodb://localhost:27091/?replicaSet=rsFeedback2`.
  Both containers shared one network namespace with ports 27091/27092 published.
  An initial attempt advertised Docker-only DNS names and failed server
  selection; corrected runs passed all tests. The final run adds transactional
  reads/writes for URI-only, URI-plus-keyword and keyword-only non-primary
  preferences, with transactions explicitly routed to primary.
- Historical SQL regression suite: **61 failures / 2 errors** in normal order,
  **62 failures / 2 errors** in reverse, eight skips. The complete failing-test
  identity sets match fresh runs against actual PR target `django-5.2` at
  `af720ea115397188e94f3a4e5824b75e525db484` in both orders.
- New regressions fail against previous PR head `c0d497c`: the updated
  lifecycle tests report six failures/eight errors, and the real-database
  closed-block regression fails because raw-client access does not raise.
- Compilation and whitespace checks pass.
- Adversarial subagent review found two additional preference-compatibility
  cases (semicolon URI separators and mixed-case keys); both were fixed and
  independently rechecked. Final recheck reports no remaining findings.
- A separate Claude security review reports no trust-boundary vulnerabilities;
  it was read-only/source-only, not a full codebase audit.
- Claude's separate code review identified inherited non-primary transaction
  routing and two documentation gaps. Transactions now explicitly select
  primary; documentation distinguishes split-preference pool identity and
  explicitly lists unsupported `read_preference` objects/`DriverInfo`.
  The adversarial subagent independently verified this follow-up. Its real
  database regression fails without the explicit-primary fix with PyMongo
  `InvalidOperation` on transactional reads.

The earlier dated evidence below remains historical.

## PR #2 feedback verification, December 2, 2026

Revalidated with the same Python/Django/PyMongo versions below and a fresh,
disposable local MongoDB 6.0 primary/secondary replica set. No deployed service
was changed.

- `tox -e lifecycle`: **29 tests pass in each order**, including real-fork
  probes that reject repeated child cursor/raw-client access inside nested
  atomic blocks, recover after both blocks exit, and preserve the parent's
  client/session. String read-preference settings match real PyMongo parsing;
  invalid settings identify the option and alias. Both shutdown failures are
  logged and all clients are attempted before the first error is raised.
- `DJONGO_TEST_MONGODB_URI='mongodb://localhost:27081/?replicaSet=rsFeedback'
  tox -e lifecycle-integration`: **10 tests pass**. The added regression proves
  writes inside `atomic()` nested under `atomic(savepoint=False)` persist after
  wrapper close. The extended ORM/native-manager test provokes a real duplicate
  key error in `bulk_create()`, then verifies a native update persists outside
  the exited atomic block. Existing rollback, relation, session isolation,
  routing, socket and driver recovery checks also pass.
- Both database regressions fail against the unchanged PR head `b7b440a`.
  Targeted configuration, transaction, fork and shutdown-log regressions also
  fail against that revision before the fixes.
- `tox -e sql-regressions`: the **same 61 failures and 2 errors in normal
  order, 62 failures and 2 errors in reverse**, with eight skips. Compared the
  complete failing test identities against a fresh archive of `b7b440a`; both
  sets are identical. The feedback fixes add three tests to the mock suite
  (109 total); they do not repair the historical SQL expectations.

The original implementation evidence below remains dated November 30.

Validated locally on November 30, 2026. No application dependency was upgraded
and no staging, production or DocumentDB operation was performed.

## Changes and ownership

The process registry shares only native Mongo clients and pools. Wrapper cleanup
ends only its own transaction/session, detaches its handles and leaves the pool
available across idle intervals. Client construction and close happen outside
the registry lock. Child processes replace inherited registry synchronization
and reacquire wrapper handles without closing inherited clients or sessions.
Read preferences belong to each wrapper's database handle. Nested atomic blocks
join one Mongo transaction; inner rollback breaks the outer block and the next
transaction starts cleanly. Clone cleanup now closes the wrapper.

Call-site review covered SQL operations in `djongo/sql2mongo/query.py`, relation
writes in `djongo/models/fields.py`, cursor dispatch, transaction cleanup and
clone cleanup. SQL and relation operations already obtain their session from
`djongo_connection.session`. Cursor creation now validates broken transactions,
including the native relation-manager access path. The unused database-handle
`session` attribute assignments were removed.

## Environment and commands

A fresh virtual environment and tox environments were created independently of
the consuming backend's installed packages. Runtime: CPython 3.14.2, Django
5.2.9, PyMongo 4.15.5, gevent 26.4.0, sqlparse 0.5.5. Tox installs this checkout
and its declared test dependencies. The backend interpreter executable was
used only to bootstrap the independent virtual environment.

```sh
tox -e lifecycle
tox -e sql-regressions
DJONGO_TEST_MONGODB_URI='mongodb://localhost:27071/?replicaSet=rs0' \
  tox -e lifecycle-integration
```

MongoDB 6.0 ran in temporary local Docker containers with a primary on port
27071 and a non-voting secondary on 27072, poll monitoring, and test commands
enabled for real server failpoint tests. No existing database container was
modified. Integration tests drop only their dedicated `ifr561_lifecycle`
database. Socket probes use `ifr561_sockets` and issue only ping/status commands.

## Focused tests

The focused tox environment passes **26 tests in normal order and 26 in reverse
order**: 16 lifecycle/transaction tests, seven existing collector tests and three
existing wrapper tests. Fresh subprocess probes additionally cover:

- Twelve distinct request greenlets, ages zero and unlimited, request signals
  and explicit task closes: one constructed client and zero closes until reset.
- Eight simultaneous greenlet acquisitions with a yielding constructor,
  importing Djongo both before and after gevent patching; losing candidates
  close and all callers receive one published client.
- Forks with and without parent connection state, raw-client and cursor access,
  a registry lock held by a parent thread, inherited active sessions and
  continued parent use. Each child acquires a fresh client and never closes the
  parent's client/session. Subprocess timeout bounds deadlock detection.
- No Djongo interpreter-exit handler registration (PyMongo dependencies are
  imported before observing Djongo's registration behavior).

Other assertions cover thread races, constructor retry, ordered/type-sensitive
configuration identity, URI routing separation, fixed-offset timezone wrapper
copies, unsupported-value error redaction, independent schema/cache/session
state, shared-client clone cleanup, idempotent explicit teardown, and cleanup
through transaction start/commit/abort errors.

## Real database tests

The replica-set suite passes **nine integration tests**, exercising:

- Actual primary and secondary selection using alias database handles sharing
  the same client.
- Persisted ORM inserts, updates and query results across nested atomic blocks.
- Real ArrayReferenceField relation writes committing/rolling back with their
  owner's session and rejecting writes after a caught inner rollback.
- Commit, outer rollback, caught inner rollback, `savepoint=False` inner
  rollback, writes after inner exit and successful subsequent transactions.
- Independent simultaneous sessions: closing the first wrapper aborts only
  its writes and leaves the second able to write and commit.
- Closing a wrapper while another cursor/borrower remains usable.
- Parent and child processes performing real ping/cursor operations through
  independently owned clients, followed by continued parent use.
- A server failpoint holding the only pooled socket: another operation raises
  native `WaitQueueTimeoutError`. A server-closed connection raises native
  `AutoReconnect`, then a subsequent operation succeeds on the retained client.
- Socket creation remains constant between one and three request batches.

## Before/after real sockets

The same [socket probe](../../../tests/mock_tests/socket_probe.py) ran in fresh
interpreters against an archive of pre-implementation commit `655bda4` (same
Djongo code as `6b51639`) and this implementation. A separate observer warms its
connection before sampling `serverStatus().connections.totalCreated`, so its
initial connection is excluded from each delta. Probes run sequentially to
avoid including one another's connections. Pool limit is four; server monitoring
mode is `poll`.

| Code | 4 requests / 1 batch | 12 requests / 3 batches |
|---|---:|---:|
| Baseline | 13 | 24 |
| Implementation | 5 | 5 |

The regression test asserts equal implementation deltas and bounds the first
batch by pool size plus one monitoring connection per discovered server.
These are local measurements of actual connections, not projected cloud
capacity or evidence of a deployed remediation.

## Historical suite limitation

| Full mock suite | Baseline | Implementation |
|---|---|---|
| Default order | 90 tests; 61 failures, 2 errors, 8 skips | 106 tests; 61 failures, 2 errors, 8 skips |
| Reverse order | 90 tests; 62 failures, 2 errors, 8 skips | 106 tests; 62 failures, 2 errors, 8 skips |

The failing test identifiers match the baseline independently in each order.
Many SQL mock expectations omit existing `session=` arguments. The additional
reverse-order failure is the existing `TestAlterTableAddConstraint.test_fk_refs`
test, which also fails in reverse on the unchanged baseline. The two errors are
also unchanged. `tox -e sql-regressions` reports failure; it is not an all-green
suite. The legacy Python 3.6/3.8 and Django 2.x matrix was not run; those runtimes
are unavailable and several tox commands reference absent legacy paths.

## Remaining release gates

- Construct backend must correct `get_mongo_db(alias)` to return the wrapper's
  database handle in the same release as the Djongo pin. Documentation alone
  does not fix current raw-client routing. The reviewer-requested alias warning
  is supplied in the backend README and AGENTS guidance through
  [Construct backend PR #1480](https://github.com/terabase-energy/construct-backend/pull/1480).
- Budget and configure pool/checkout/idle/selection limits per workload and
  independent Celery result-backend client. Add worker shutdown hooks and
  remove the backend fixture that patches the replaced savepoint methods.
- Audit caught exceptions in nested atomic blocks and verify the consuming
  application with its complete dependency set.
- Run DocumentDB validation and independently refresh each environment's
  topology, live-process limits and fleet budget. Measure burst/idle reuse and
  worst permitted rollout overlap including draining/terminating workers.
