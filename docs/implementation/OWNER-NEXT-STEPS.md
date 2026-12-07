# Owner-only next steps

These steps are deliberately not performed by automated repository work. They involve private signing material, account/billing terms, or an external provider request.

## 1. Credential hygiene

- If a Gemini API key was exposed in terminal output, logs, chat, screenshots, or committed history, revoke it in the provider console and create a replacement only if a later approved live test needs one.
- Do not paste keys into chat, issues, PRs, source files, or shell commands that may be logged.
- Keep credentials outside the repository and restrict file permissions.

## 2. Local sandbox owner attestation

- Re-run the repository's documented local proof command on the exact host intended to run the Worker.
- Review the generated report and evidence before signing. The report must demonstrate the complete required checks and must match the current runner/adapter digest and host identity.
- Sign only the exact report digest using the protected owner key and the documented attestation command.
- Never edit a proof report after signing. Any code, runner, host, or proof-suite change that invalidates the digest requires a new proof run and new signature.
- Do not treat the unsigned local-5 report as a trusted qualification.

## 3. Provider adapter and model qualification

- Obtain an independent reviewer for the provider adapter and model qualification manifests. The reviewer must not be the code author or the owner signing their own approval.
- Confirm the exact provider terms version, data-use policy, allowed data classifications, model ID, adapter digest, and expiry.
- Have the independent reviewer sign the canonical manifest payload using their own protected key.
- The owner separately verifies and pins the reviewer's public-key fingerprint through the documented trust-store process.

## 4. Live Gemini invocation (not authorized by this roadmap)

Before any real request, separately decide and record:
- Whether the provider terms permit the intended source-code/data classification.
- Whether the key/project can incur charges and the maximum acceptable spend.
- Exact model ID, input/output token caps, task digest, approval scope, and one-call limit.
- Whether the exact run is approved.

Use the documented live-run command only after all technical gates and approvals are independently verified. No live provider request is part of the current hardening work.

## 5. Merge and release

Review the final PR, its CI evidence, and independent security review. Merge or deploy only after explicit owner approval.
