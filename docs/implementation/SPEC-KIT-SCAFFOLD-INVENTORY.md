# Spec Kit scaffold inventory adapter (v1)

The Factory has qualified the Spec Kit CLI release `1.4.5` at immutable upstream commit
`6ba8beefff8d6408cadd62038e92d459093e33a8` for disposable, headless scaffold generation.
That qualification does not qualify an Agent, Worker, project repository, or runtime.

## Read-only inventory

`software_factory.spec_kit.inventory_scaffold(root)` inventories a generated scaffold
without invoking Spec Kit, executing generated scripts, importing skills, or writing files.
It records bounded SHA-256 digests and classifies files:

- Factory-owned Constitution/templates: `factory_review_required`.
- Integration/workflow metadata: `metadata_review_required`.
- All other files, including generated `.github/skills` and scripts:
  `excluded_unreviewed`.

No file is adopted automatically. Every entry has `adopted=false`; the manifest reports
`adoption=disabled_review_required`. The root, files, and directories must not be symlinks.
Default limits are 500 files, 2 MiB per file, and 10 MiB total.

## Provenance and limits

The caller-supplied version and commit must match the Factory pin. This is a provenance
claim, not cryptographic proof that the scaffold was produced by that source. The inventory
does not inspect file semantics, validate templates, or certify the generated instructions.
A future import operation must be a separate, explicitly reviewed feature with its own
allowlist and tests.

The module performs no subprocess, network request, project-code execution, or filesystem
write. It is independent of G-A/G-B and does not change any runtime execution gate.

## Verification

```bash
python -m pytest tests/test_spec_kit.py -q
python -m pytest
```
