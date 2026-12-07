## R2 implementation update — authenticated Worker approval

The dispatch store now requires an externally attested owner decision for the exact current `worker.execute` approval version. It joins the immutable decision-principal binding to the one-time assertion-consumption ledger and checks the exact operation ID/audience, owner role, and high assurance inside the dispatch transaction. Caller-asserted approvals remain non-authorizing.

Test fixtures for orchestration, full-flow, Workforce lifecycle, dispatch binding, and Gemini dispatch now use ephemeral signed owner identities. A forged owner-shaped binding without its matching consumed assertion is rejected. The CI smoke script no longer self-approves or creates a dispatch when no host identity provider is available.

Latest CI #2036 passed **1,229 tests in 129.02s** on commit `79f8276234fbaae132e2a7f48d28edc85fe29729`.

**R2 dispatch approval check: implemented and test-verified. Overall Worker readiness remains blocked** by the absence of a production host identity adapter, unqualified local sandbox evidence, and the unresolved external-call TOCTOU reservation/indeterminate-state protocol. No PR, merge, or deployment has occurred.
