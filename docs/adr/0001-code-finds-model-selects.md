# 0001. Code finds quotes, the model only selects them

**Status:** accepted, built in S1 and S2

## Context

The brief asks for verbatim quotes and treats accuracy as the first priority. A language model asked to "extract the quotes" from an article will sometimes change a word, join two sentences, or attribute a remark to the wrong person, and the output looks just as confident when it does. Checking afterwards catches some of this, but a check can only reject; it cannot recover the right text.

## Decision

Split the work by what each side does reliably.

- **Code finds** every candidate: each span between quotation marks, with its paragraph and character offsets, and each sentence of reported speech whose attribution verb names a speaker.
- **The model selects.** It sees the candidates as `C1..Cn` and answers with IDs, a speaker and topic tags. A JSON schema limits the IDs to that article's list.
- **Code writes** the quote by copying the candidate's text, and keeps the model's speaker only if that exact string occurs in the article.
- **Code verifies** every quote with ten deterministic checks (V1–V10) before it is stored.

An import contract makes this a rule rather than a habit: CI fails if `quotes.verify` or `quotes.report.render` imports `quotes.llm`.

## Consequences

- A quote cannot be invented or altered by the model: there is no path from model output to quote text.
- Recall is bounded by the code: a remark the extractor never offers cannot be selected. The evaluation measures this directly (passage recall).
- Key statements without quotation marks depend on attribution verbs, so unusual phrasing is missed. They are shown as *Reported:*, never as quotes.
- Prompt injection inside an article can at worst change which real candidates are chosen (see [SECURITY.md](../../SECURITY.md)).
