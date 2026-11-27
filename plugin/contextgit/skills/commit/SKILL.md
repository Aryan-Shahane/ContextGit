---
name: commit
description: Stage a proposed context update from this conversation as a local draft for human review.
disable-model-invocation: true
---

Extract only DURABLE, relevant context from this conversation: decisions, constraints, verified facts, experiment results and open questions. Do not include raw transcripts, secrets, credentials or personal data.

Rules:
- Reuse existing stable keys (check with `get_context` first); new keys look like `architecture.cache`.
- Use `kind` fact | requirement | decision | preference | experiment | open_question.
- Unverified ideas stay `status: proposed`. Never turn a hypothesis into an accepted/verified fact, and never invent credentials, metrics or experience.
- Set `provenance.source` to what the claim came from.

Call `stage_context` with the patch and the `expected_head` from `context_status`. Show the user the returned diff. Then tell them to review and publish OUTSIDE Claude:

`contextgit drafts show DRAFT_ID` then `contextgit commit DRAFT_ID -m "<message>"`

Do not commit on the user's behalf, and never attempt to run `contextgit commit` yourself.
