# Security tests

They live next to the code they protect:

| Topic | Where |
|---|---|
| Organization isolation, roles, sign-in, support access, agent identity | `apps/server/tests` |
| Approvals, dispatcher checks, database guards | `apps/server/tests/test_maintenance.py` |
| AI clients: scopes, revocation, what they can see | `apps/server/tests/test_ai_api.py`, `apps/mcp-server/tests` |
| Signatures, replays, planted links, fixed programs | `apps/executor/tests` |
| The whole path from AI proposal to result | `apps/server/tests/test_journey.py` |

This folder is reserved for tests that need several deployed services.
