# Trusted host identity integration boundary

## Scope

The `TrustedHostIdentity` adapter is a provider-neutral application boundary.
It derives author and reviewer subjects from a signed principal assertion
obtained from a request-scoped host adapter, then delegates to the existing
revision, approval, and deployment authorization services. Callers of this boundary do not supply
`actor_id` or `reviewer_id` strings.

## Request lifecycle

- Construct a fresh `TrustedHostIdentity` instance for each authenticated
  host request that performs one SDD identity or deployment authorization operation.
- The instance permits exactly one assertion attempt. It is consumed before
  reading or verifying the assertion, so invalid assertions cannot be retried
  with a substituted payload in the same request context.
- Do not cache or share the instance across requests, users, threads, or
  asynchronous tasks.
- A second operation must use a newly constructed instance backed by the
  authenticated session for that new request.

The single-use transition is protected by a process-local lock, so concurrent
calls on the same instance cannot both obtain the assertion. The lock does not
coordinate separate processes or hosts.

This is an in-process single-use guard, not a distributed replay cache. It
does not prevent a malicious or misconfigured host from replaying a still-valid
signed assertion through newly constructed instances. The host assertion
source and identity authority remain responsible for binding the assertion to
the currently authenticated session and preventing cross-session reuse.

## Session-bound assertion schema v2

The host identity boundary requires schema v2 assertions that sign all three
session-scoping claims:

- `audience`: the intended Factory host/application identifier; for deployment it is additionally bound to the exact action and plan digest;
- `session_binding_digest`: a SHA-256 digest representing the currently
  authenticated host session, supplied independently by the request-scoped host
  adapter and compared exactly by the verifier;
- `assertion_id`: a unique, opaque identifier for the signed assertion.

For deployment authorization, the exact audience is
`software-factory:deployment:<action>:<subject_digest>`, where action is one of
`deploy.preview`, `deploy.staging`, or `deploy.production` and `subject_digest`
is the SHA-256 digest returned by the deployment plan. The host must calculate
the plan first, bind the request assertion to that exact audience, then pass a
request-scoped callback to the deployment broker. `authorize_deployment`
consumes the assertion once and rejects any action or digest mismatch.

The host adapter must derive the session digest from a session-specific,
high-entropy value held by the authenticated host session. It must never expose
or persist raw cookies, bearer tokens, or session secrets through this boundary.
The identity authority must sign the digest and audience into the assertion.
The host adapter returns the current session binding separately from the signed
assertion so the verifier does not trust the assertion to define its own expected
session.

Schema v1 remains available to internal/legacy verification paths, but the
host identity boundary rejects it. Session-bound v2 assertions are checked
again by the revision/approval persistence services using the same expected
audience and session digest.

This prevents a valid assertion bound to one session or audience from being
accepted through this boundary in a different session or application. The
Factory also persists every consumed schema-v2 `assertion_id` in the
append-only `principal_assertion_consumptions` ledger. The unique primary key
rejects reuse across processes sharing the same Factory SQLite database. The
consumption row is committed in the same SQLite transaction as the protected
revision registration or approval decision, so a failed operation rolls the
consumption back and a successful operation cannot be replayed.

This is a database-scoped replay guarantee, not a cross-replica distributed
consensus service. Deployments using independent database copies must not treat
those copies as one global replay domain; their identity authority must still
prevent assertion reuse across those domains and issue short-lived assertions.

## Trust requirements

A production host must:
- obtain the assertion from its already-authenticated, request-scoped session;
- ensure the source cannot return an assertion for a different browser/user
  session or a stale cached principal;
- configure `TrustedPrincipalAttestationGate` with independently pinned
  Ed25519 signer keys, allowlisted issuers and authentication contexts;
- keep trust-store access and gate construction in trusted host composition,
  never in project code, CLI flags, or untrusted task payloads;
- request `product_owner` (or the configured author role) for revision
  registration, `reviewer` for SDD approval decisions, and `owner` for deployment
  authorization;
- fail closed when no source, assertion, trust store, or valid signature exists.

The signed subject is initially read only to select the expected subject for
signature verification. It becomes authoritative only after the gate verifies
the signature, signer pin, issuer, role, assurance, freshness, and context.

## Deliberate limitations

This change does not integrate an identity vendor, implement login/session
management, or configure production keys. The test source is a test double,
not evidence of a production identity provider. No default host adapter is
installed or enabled. Existing lower-level service functions remain available
for internal migrations and legacy caller-asserted workflows; those records
remain untrusted.

No CLI identity flags, login/session provider, production identity source, approval
UI, model egress, or sandbox activation are added. The deployment identity method
is only a provider-neutral verification boundary; a real authenticated host must
still supply the signed assertion. A trusted review remains a review decision only.
