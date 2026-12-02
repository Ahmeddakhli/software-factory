# Independent Provider Adapter Attestation v1

`software_factory.provider_adapter_attestation.ProviderAdapterAttestationGate` implements the injected adapter-qualification callback expected by `invoke_resource_aware_model`.

## Manifest binding

The signed manifest binds:

- Provider ID and local/remote classification
- Exact SHA-256 adapter artifact digest
- Explicit model ID allowlist
- Exact provider terms version
- Eligible data classifications
- Source-code processing permission
- Issue and expiry timestamps

The gateway now includes the selected model ID in each adapter qualification claim. A manifest for another model, provider, adapter digest, terms version, or privacy capability does not qualify.

## Trust requirements

The gate requires:
- A pinned Ed25519 trust store loaded from a protected file outside the project workspace.
- An out-of-band map of independent signer IDs to public-key SHA-256 fingerprints.
- Explicit owner signer IDs; owner approval keys are rejected as independent adapter reviewers.
- A signed manifest with a valid signature digest and manifest digest.
- A fresh, timezone-aware validity window no longer than the configured maximum (up to 365 days).

No signing keys are generated, no signer is automatically trusted, and no manifest is self-approved. A missing, malformed, expired, mismatched, or unverifiable manifest returns false.

## Example manifest shape

```json
{
  "schema_version": 1,
  "provider_id": "google-gemini",
  "adapter_digest": "64-lowercase-hex",
  "model_ids": ["gemini-3.5-flash-lite"],
  "is_local": false,
  "terms_version": "exact-accepted-terms-version",
  "eligible_classifications": ["public", "internal"],
  "supports_source_code": true,
  "issued_at": "2026-12-02T12:00:00+00:00",
  "expires_at": "2027-01-01T12:00:00+00:00",
  "attestation": {
    "status": "approved",
    "signer_id": "independent-reviewer",
    "algorithm": "Ed25519",
    "signature": "base64-signature",
    "signature_digest": "64-lowercase-hex"
  },
  "report_digest": "64-lowercase-hex"
}
```

The signer signs the canonical manifest payload excluding `report_digest` and the signature fields. The trust store pins the signer's Ed25519 public key, while the gate separately pins the public-key fingerprint out of band.

## Operational boundary

The gate can be passed directly as `adapter_qualification_verifier` to the generic model invocation gateway. It qualifies adapter identity only; the selected model must still pass the Resource-Aware Inference model-qualification verifier, and remote invocation must still consume exact Model Egress Broker approval.

CI uses ephemeral test keys and local temporary files only. No real signing keys, API keys, provider requests, or cloud resources are involved.


## Runtime binding integrity

The generic invocation gateway computes SHA-256 over the regular Python source
module that defines each adapter and requires the supplied binding digest to
match. It rechecks that digest immediately before adapter qualification and
routing, before any remote approval can be consumed. Non-source adapters and
source modules larger than 4 MiB fail closed and require a separately reviewed
artifact loader. This digest binds the defining source module; it does not by
itself attest third-party dependencies or the Python interpreter/runtime.


## Preparing a manifest for independent review

The Factory exposes pure helpers; they do not generate keys or sign on the
owner's behalf. Compute the adapter digest from the loaded source-backed
adapter with `compute_adapter_source_digest(adapter)`, then call
`build_provider_adapter_manifest(...)` with the exact provider/model/terms
and privacy capabilities. The reviewer signs the bytes returned by
`provider_adapter_manifest_signing_payload(manifest)` using their own
Ed25519 private key. Pass the resulting 64-byte signature to
`finalize_provider_adapter_manifest(manifest, signature=...)` and store the
final JSON manifest outside project workspaces with restrictive permissions.

The private key remains with the independent reviewer. A local owner key,
test key, or generated-in-repository key is not an independent attestation.
