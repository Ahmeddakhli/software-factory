# Local skill inventory and digest pinning (T-017)

The Factory can inventory local skill folders without loading or executing them.

## Discovery roots

Only these project-relative directories are scanned:

- \`skills/\`
- \`.agents/skills/\`
- \`.claude/skills/\`
- \`.codex/skills/\`

Each immediate child directory is considered a skill only when it contains a regular \`SKILL.md\` file. Symlinks and non-regular files are rejected. The default limits are 200 files and 5 MiB per skill.

## Digest and trust model

The inventory hashes each regular file, then hashes a canonical sorted list of relative paths, file sizes, and per-file SHA-256 digests. The resulting package digest changes when any discovered skill file changes.

New entries always have:
- \`trust_status=Unreviewed\`
- \`permission_grants=[]\`
- \`execution_enabled=false\`

A matching digest proves only that the scanned bytes match the saved inventory. It does not prove that a skill is safe, trusted, or authorized. Skills cannot grant permissions, and this feature never loads or executes skill instructions.

The inventory manifest is written to an explicit output path outside the scanned project root. It contains relative skill paths and digests, not absolute project paths.

## CLI

\`\`\`bash
sf skill scan --root <project-directory> --output <factory-managed-inventory.json>
sf skill verify --root <project-directory> --manifest <factory-managed-inventory.json>
sf skill status
\`\`\`

The current Software Factory repository has no skill directories, so its scan correctly reports \`no_skills_found\`. External or project-local skills remain unreviewed until a separate human review and trust workflow is implemented.
