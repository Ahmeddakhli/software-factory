# Research Source Register

This register distinguishes verified repository artifacts from ideas recovered from conversation. Add exact source URLs and timestamps when available.

| ID | Source / subject | What was retained | Verification state | Required follow-up |
|---|---|---|---|---|
| SRC-001 | Claude-assisted Software Factory design discussions (Nov–Dec 2026) | Resource-Aware Inference, Adaptive Model Fleet, Factory-owned Custom Delegation, Context Engineering, Orchestrator–Workers, policy boundaries | Conversation-recovered synthesis; original transcript not attached here | Add export or final Claude decision summary |
| SRC-002 | Video discussion of smolmaxxing | Small/local models on constrained consumer hardware; investigate edge/ARM inference and qualification | Research lead only; claims not independently re-verified in this commit | Add exact GitHub URL, commit, video URL, and timestamps |
| SRC-003 | Matt Pocock engineering skills | Spec-first implementation, TDD, frequent checks, final suite, separate code review | User-requested workflow; skills read in a prior session | Record exact skill versions/digests in trusted-skill inventory |
| SRC-004 | Software Factory architecture decisions in conversation | Local-first, Free-first, modular monolith, one Coordinator, one Worker MVP, gated remote inference, progressive deployment | Accepted direction as captured in conversation summary | Reconcile against canonical ADRs and decision register |

## Evidence rules

- A video demo is not proof of general hardware support or production readiness.
- A GitHub star count is not a quality, security, or maintenance guarantee.
- A repository is not approved for dependency use until its license, code, dependencies, release/commit, and security posture are reviewed.
- A model is not approved for automatic routing until capability and resource qualification evidence exists.
- Conversation summaries are useful provenance, but do not replace original source URLs, transcripts, or signed-off ADRs.
