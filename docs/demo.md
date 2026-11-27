# Demo

## Automated (no Claude needed)
```bash
python scripts/demo.py
```
Starts an isolated temp server, provisions Alice/Bob, runs the hackathon and resume scenarios over real HTTP, then reads merged `main` through a real stdio MCP client for both profiles. All fixtures are fictional.

## Manual live-Claude smoke test (NOT run by the build)
1. `contextgit serve` in one terminal; `contextgit admin create-user alice` / `bob`.
2. Each user: `contextgit login --server URL --profile NAME`. Alice: `contextgit workspace create hackathon --from-dir examples/hackathon/initial`, `contextgit invite hackathon`; Bob: `contextgit join CODE`.
3. `contextgit branch backend-experiment -w hackathon` (Alice), `contextgit branch performance-experiment -w hackathon` (Bob).
4. In two terminals: `contextgit start -w hackathon -b <branch>` (each user's own Claude login). Ask each Claude to run `/contextgit:commit` after making a finding.
5. In a normal shell: `contextgit drafts list`, `contextgit drafts show ID`, `contextgit commit ID -m "..."`.
6. `contextgit mr open --source backend-experiment` ... Alice resolves/merges (`contextgit mr resolve`, `contextgit mr merge`), then `contextgit start -w hackathon -b main` shows the merged context.

## 60-second script
"Our hackathon context lived in one person's chat. With ContextGit, Alice and Bob branch the same approved `main` (C0). Each runs their own Claude session on their branch; Alice picks PostgreSQL, Bob tries MongoDB plus a cache. Main stays untouched. Alice merges her branch. Bob's merge request shows the database conflict next to a clean cache change; Alice keeps PostgreSQL, accepts the cache, merges. A fresh session on main has both. For my resume: tailoring branches never touch the master, and I merge only the new verified accomplishment, excluding drafts."
