# Model routing and remote egress broker (T-024)

The model routing module selects a provider route; it does not invoke a provider or open a network connection.

## Local-first routing

An available local provider wins by default. If no local provider is available, the route is denied unless a remote provider, Model Egress Broker, and exact per-attempt approval are supplied.

## Remote egress requirements

Remote authorization checks:
- Exact Context Builder bundle SHA-256 digest, including its source-data policy, provenance, derived classification, and source-code flag.
- Project and WorkItem identity embedded in the context bundle.
- Data classification derived by the Context Builder and matching the request.
- Source-code presence derived by the Context Builder and matching the request.
- Provider eligibility for the data classification.
- Explicitly accepted current provider terms version.
- Provider permission to process source code when the bundle contains it.
- Estimated cost not exceeding the approved micro-USD cap.
- One-time `model.remote` approval scoped to project, WorkItem, attempt, Worker, provider, terms version, classification, source-code flag, and cost limits.

The approval is consumed once. Replays fail. Policy denials happen before approval consumption.

Provider descriptors and accepted-terms metadata are Factory-owned configuration; Workers must not be allowed to supply or alter them. The current descriptor file interface is for controlled development/tests only, not a Worker-facing API.

## CLI

```bash
sf model route --request-file <request.json> --local-provider-file <local-provider.json>
sf model status
```

The route result reports the selected provider and reason, but `model_invoked=false` and `network_request_performed=false`. Actual local/remote provider invocation and provider credential brokering are not implemented in this milestone.
