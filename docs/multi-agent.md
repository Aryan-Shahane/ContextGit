# Multiple models at once

`main` stays the single ground truth. Models never write to it: every agent works on its own branch pinned to the `main` commit it started from, and only a human-approved merge request changes `main`.

## Fan-out, then fan-in
```bash
contextgit fanout run -w hackathon --task "Compare Postgres vs Mongo for our read pattern" --agents claude,codex,gemini
contextgit fanout commit TASK_ID -w hackathon      # review + publish each agent's staged draft to ITS branch
contextgit fanout synthesize TASK_ID --agent claude # one agent proposes a single merged patch on a new branch
contextgit mr open --source <synth-branch> --target main   # then review/resolve/merge as usual
```
- `fanout run` creates one branch per agent from the same base commit and runs each CLI headless in *your own* logged-in session (Claude `-p`, Codex `exec` read-only by default, Gemini `-p`). Output is not uploaded; agents stage drafts locally through MCP.
- Agent entries should be `proposed`; only your reviewed merge makes them part of `main`.
- When one merge moves `main`, other agents' merge requests go stale (409) and must be reopened and re-reviewed. Disagreements between agents are ordinary merge conflicts.

## Agents prompting agents (opt-in)
Agents can call the `request_handoff` MCP tool. By default the request is `pending` until you run `contextgit handoff approve ID` then `contextgit handoff run ID`. A workspace owner can allow auto-launch with `contextgit autonomy on -w WS` (off by default; `off` to disable).

Server-enforced limits (not just client-side): handoff depth ≤ 2, ≤ 6 handoffs per task, prompt ≤ 8,000 characters, only the requester's machine may run its handoff, every create/approve/run is audited. Launches use no shell and no bypass or auto-approve flags, with a 10-minute timeout (`CONTEXTGIT_HANDOFF_TIMEOUT`).

## Status
Tested with a fake agent process and the real server/MCP/CLI. **Not exercised against real Codex or Gemini installs or a live autonomous run**; autonomy launches your agent CLIs, so enable it only on workspaces you trust and watch your own quota.
