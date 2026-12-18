# 0015: Agent rules in the connector, not in tool answers

Date: 2026-12-18. Replaces the permanent context of [ADR 0007](0007-vocabulary-hub-context-summaries-hybrid-search.md)
and takes up the option noted in [ADR 0009](0009-lean-answers.md) ("the permanent context once per session").

**Why.** The rules for every question (how to search, how to answer) used to come back as `context` in every
`vochub_search` answer. Models treat tool answers as data, not directions, partly as a defence against prompt
injection, so rules there are weighed rather than followed; the skill, the other copy, is only read by clients that
support skills. Directions count most in tool descriptions (every client shows them with the tools), then in the
server instructions (sent when a client connects).

**Decision.**
- Two files in `dataspace/config/` (deployment content, like `credentials.yaml`; they name sources, which is why they
  are configuration and not code): `search-rules.md`, how to search, appended to the `vochub_search` description;
  `answer-rules.md`, how to answer, appended to the server instructions and served as the skill
  `skill://accessibility-answers/SKILL.md`.
- The connector reads them at start: change a file, then restart the connector. The hub's `GET`/`PUT /context`, its
  `vochub-data` volume and the viewer's editor are gone; `vochub_search` returns `{results}` only.
- `GET /rules` on the connector returns exactly what agents get (instructions, skill, every tool description). It is
  not forwarded by the reverse proxy; the viewer's read-only **Agent rules** tab shows it, for demos and debugging.
- What a source's facts are based on stays in its catalog entry (`assessment`, [ADR 0006](0006-assessment-methods.md));
  what labels and standards mean stays in the hub. The rules hold only what applies to every question.

**Cost.** Editing the rules needs a file change and a restart instead of the viewer; changes are visible in git.
Instructions are read once per connection, so a client sees a change after reconnecting. Each `vochub_search`
answer is about 5 KB smaller.
