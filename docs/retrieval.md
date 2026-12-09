# Retrieval

> The profile goes into the prompt ranked against the posting. A picture of the idea is in the [README](../README.md#the-vector-map).

![Profile records as points in a 3D embedding space, with the posting among its nearest neighbours](img/vector-space.svg)

The whole profile used to go into every prompt. It now goes in **ranked against
the posting**, and above a surplus, trimmed to what matched.

| | |
|---|---|
| Vectors | **Pinecone** serverless, one namespace per account. `PINECONE_INDEX=memory` keeps them in-process instead |
| Embeddings | **Bedrock**, `cohere.embed-multilingual-v3` with `amazon.titan-embed-text-v2:0` behind it — the same bearer key as the chat models, over `InvokeModel` rather than `Converse` |
| Orchestration | **LangGraph**, five nodes and one cycle |

Three decisions worth the words:

**Multilingual embeddings, and one index.** The profile is stored in three
languages and a posting arrives in whichever one the company wrote it in, so the
index and the query are routinely in *different* languages. Chunks are built from
the English rendering only, and a Portuguese posting still matches them —
measured at 0.487 against a relevant English record and 0.352 against an
irrelevant one. An English-first model would have needed an index per language.

**A match is an id, never text.** Retrieval hands back ids; the selector filters
the material it already loaded. So retrieval cannot paraphrase a company name on
the way through, and the fidelity check still compares against the untouched
profile.

**Reordering and trimming have different rules.** Reordering is lossless, so it
always happens. Trimming drops records, so it only happens above a floor and
never below it: a profile with four jobs keeps all four, because a retrieval
that returned two would be deciding on a similarity score that the other two do
not exist. A profile with thirty comes down to a considered handful, and that is
where the prompt stops growing with the profile.

Without a Pinecone key the vectors stay in this process; without a Bedrock key
there is no retrieval at all and the whole profile goes into the prompt, which is
what happened before any of it existed. It is an optimisation, and it is wired so
that an embedding endpoint having a bad minute cannot fail a generation somebody
paid a credit for.
