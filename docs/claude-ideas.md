# Claude's ideas

Ideas that Claude, the AI assistant, has proposed while working on this repo. Each one names the entries in
`docs/what-went-wrong.md` it came from.

**None of these is a rule.** Claude wrote them without Avi's approval, so nobody follows them as rules,
Claude included. An idea becomes a rule only when Avi approves it; it then moves into the project's rules and
its entry here says where. Avi's decisions are tracked in avidrucker/cross-repo-experiments#8.

To add one, give it the next number and the what-went-wrong entries behind it. Don't reword an existing idea:
if one turns out wrong or ineffective, add a new one and say so to Avi.

## Ideas (proposed, none approved)

1. **Check that a measurement ran the way CI runs it** (same paths, drivers and services) before using or
   reporting it. (WWG-3, WWG-4) It is close to `RULES.md` H4 (evidence names its entry point); whether to
   extend H4, add a rule, or drop this idea is Avi's decision, in avidrucker/cross-repo-experiments#8.
2. **Count from the artifact, not from memory.** (WWG-1)
3. **When a request names something that does not fit (a merged PR, a closed issue), say which one is meant, and
   why, before acting, or in the same reply.** (WWG-2)
4. **A measurement that finishes suspiciously fast is checked before use.** (WWG-3)
5. **Keep a `final_state` field naming the top-level `<final>` that ended a session**, so callers can still tell how
   it ended once the configuration is empty. Claude added it in 51760ae (2026-12-18) without Avi's approval. Tony's
   engine has no such field, and the goal is to match Tony's spec, so it is being removed (#91).
