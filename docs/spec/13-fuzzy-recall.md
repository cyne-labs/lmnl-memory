# 13. Fuzzy recall and the gate subject fix

## Gate: subject matching ignores the value's words

`gate.scan` used to treat a sentence as mentioning a key when every subject token matched some token anywhere in the sentence. Two defects let words from the value stand in for the subject: single-digit tokens were dropped from subjects entirely, and a subject word could be satisfied by the value. "The service 4242 database is engine 5." was flagged against `service 5 database` (value `engine 5`).

Fix:

- Subject matching uses `subject_tokens`, which keeps single digits (so the `5` in `service 5 database` counts).
- When testing key K against value V, V's tokens are removed from the sentence's token multiset, once per occurrence, before the subject is matched. A subject word that also appears in the value still matches if the sentence says it twice (subject `redis cache`, value `cache cluster`).
- The same test applies to the grounded-value check and to the ungrounded path.
- Matching stays order-independent, and the candidate index (`KeyList`, `_index_for`) is unchanged apart from using `subject_tokens`.

## `fuzzy_recall`

Typo-tolerant search, separate from `recall` (which is unchanged). Arguments, results, `limit` 1-50 validation, `include_superseded` and errors are the same as `recall`. Results are sorted by `score` descending, then numeric id.

Wired as: `tools.fuzzy_recall`, `Memory.fuzzy_recall`, the MCP tool ("Typo-tolerant search. Use when recall finds nothing."), the CLI, the pi tool `lmnl_fuzzy_recall`, and the gateway served tool `lmnl_fuzzy_recall`. The rules text says: if `recall` finds nothing, try `fuzzy_recall` before concluding that memory has nothing.

Scoring: each query token (normalised, alphanumeric) takes its best similarity among the memory's tokens: exact 1.0; prefix of 3 or more characters 0.7-1.0; Damerau edit distance within 1 (tokens of 4-7 characters) or 2 (8 or more); a two-letter token that is an initial-anchored subsequence of a longer word (`db` for `database`) 0.6. The score is the mean over query tokens; below 0.5 is dropped.

### Native or Python?

Hybrid. Relate's FULLTEXT index supports `term*` (prefix) and `term~N` (edit distance N), OR-ed across terms; there is no OPTIONS clause. Native search picks up to 1000 candidates, so the work goes through the graph store. Native scores are BM25-style and not in 0..1 (they are 0 for words in every memory, and `~` ignores transpositions and abbreviations), so a Python re-rank applies the scoring above to the candidates. Only the candidates and the result rows are read, and grounding is computed for the result rows and their sources only.

Limit: ordering is exact only among the 1000 native candidates; a query made only of words found in more than 1000 memories ranks within an arbitrary 1000.

Measured at 5,000 memories, in process: about 45-60 ms per call (first call about 80 ms).
