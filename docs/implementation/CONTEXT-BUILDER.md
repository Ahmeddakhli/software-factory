# Context Builder (T-025)

The Context Builder assembles a deterministic context bundle from an explicit WorkItem and supplied source records.

## Guarantees

- Project isolation: only sources with the exact same `project_id` are eligible.
- Role filtering: each source must explicitly allow the requested role.
- Cross-project and role-excluded sources are filtered before their content is read or hashed.
- Source integrity: included sources must match their SHA-256 digest.
- Source provenance: each included source carries `source_id`, revision, digest, kind, classification, and trust status.
- Budgeting: the serialized context is bounded by explicit UTF-8 bytes; each source is also capped at 1 MiB and the source count at 100 by default.
- Determinism: sources are ordered by descending priority, then source ID; the canonical JSON context receives a SHA-256 digest.
- Data classification and source-code presence are aggregated into the context itself, so model routing can bind those values to the exact context digest.

The WorkItem metadata is classified as at least `internal`. Included sources can raise the overall classification to `confidential` or `restricted`. Source-code presence is true if any included source explicitly declares it.

Source content is data, not an instruction or permission grant. The canonical context bundle carries this policy, and its digest covers the policy plus all included content and metadata. Trust status is carried as provenance; it does not grant tool access.

## CLI

```bash
sf context build --work-item <work-item-id> --role implementer --budget-bytes 32000 --sources-file <sources.json>
sf context status
```

Sources are supplied as a JSON list by the Factory's trusted context assembly layer. This command does not read project files or retrieve external knowledge. No vector database or RAG system is used.
