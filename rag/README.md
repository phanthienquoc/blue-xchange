# RAG over an exported channel

Ask questions about a channel's posts and get an answer with a link to each post it used. The input is
the JSON file from [`/export`](../docs/history-export.md).

## Ask in Telegram

In **Saved Messages** of the account Blue is signed in with:

```text
/index @channel_name
/ask Lạm phát tăng thì vàng có tăng không?
```

`/index` reads the channel and makes it searchable. Send it once, and again to pick up new posts. There
is one index: another channel replaces it. Blue needs `GEMINI_API_KEY` in its environment and
about 700 MB of free memory while a command runs.

The RAG runs as a separate low-priority process with its own packages (`/opt/rag` in the image), so it
cannot slow down or crash the copying of signals. It does not get the Telegram credentials.

## Run on the command line

```bash
python -m venv .venv-rag && .venv-rag/bin/pip install -r rag/requirements.txt
```

```bash
.venv-rag/bin/python -m rag index data/mrqdoctorlearning.json
```

```bash
.venv-rag/bin/python -m rag ask "Lạm phát tăng thì vàng có tăng không?"
```

The first run downloads the embedding model (about 130 MB). `ask` needs `GEMINI_API_KEY` in the
environment; `index`, `search` and `eval` need no key.
On the free tier the default model answers 500 questions a day, 15 a minute. `--model gemini-helium` is
stronger but allows 20 a day. Indexing 7,505 posts takes about a minute on
4 CPU cores. Running `index` on a newer export only embeds what changed.

Keep exports and the index in `data/`, which git ignores: this repository is public.

## Components

```text
index:  Loader -> Chunker -> Embedder -> Store
ask:    Retriever (keyword + vector -> hybrid) -> ContextBuilder -> Generator
```

Each one has an interface in `types.py` and is chosen in `pipeline.py`, so it can be replaced on its own.

| Component | Now | Why |
| --- | --- | --- |
| Loader | `TelegramExportLoader` | |
| Chunker | `PostChunker` | A post is one thought (median 162 characters). Very short ones join the post before. |
| Embedder | `FastEmbedder` (`multilingual-e5-small`, 8-bit) | Runs locally; best in the comparison below. |
| Store | `SqliteStore` | One file. At this size a full vector scan takes milliseconds, so no vector database. |
| Retriever | `HybridRetriever` | Keywords find names and numbers, vectors find other wording. Merged by rank. |
| ContextBuilder | `NeighbourContext` | Adds 1 post before and 2 after, since thoughts continue across posts. |
| Generator | `ChatGenerator` (`gemini-3.5-flash-lite`) | Names the posts behind each statement. Ids that were not sent are dropped, so a link always leads to a post the model read. Uses the OpenAI-compatible chat API, so another provider needs only a URL, key and model. |

## Search quality

`python -m rag eval` runs 30 questions from `eval/retrieval.jsonl`, each with the post that answers it.
Share of questions whose expected post is in the first 1, 5 or 12 results:

| Search | hit@1 | hit@5 | hit@12 |
| --- | --- | --- | --- |
| Keyword only | 0.37 | 0.70 | 0.83 |
| Vector only, MiniLM | 0.37 | 0.53 | 0.53 |
| Vector only, e5-small | 0.50 | 0.80 | 0.83 |
| Vector only, e5-small 8-bit | 0.57 | 0.83 | 0.87 |
| Hybrid, MiniLM | 0.50 | 0.77 | 0.80 |
| Hybrid, e5-small | 0.50 | 0.83 | 0.87 |
| **Hybrid, e5-small 8-bit** | **0.50** | **0.83** | **0.90** |

`ask` uses the first 20 results; with their neighbours, the expected post is in the context for about 93% of
the questions. The real figure is higher, because the author repeats ideas and other posts that also
answer a question do not count. With 30 questions, one question is 3 points: do not read small
differences as real.

Run `eval` before and after changing the chunker, embedder or retriever. Add a question whenever search
misses something it should have found. Answer quality is not measured yet; it was only
checked by hand on ten questions.

## Limits

- Posts were copied into the channel in bulk, so their dates are not when they were written.
- Answers report one author's opinions. They are not investment or medical advice.
- `ask` sends the question and the posts it found to Google. On the free tier Google may use them to improve its products.
- A listed source was read by the model, but whether it supports the statement is for the reader to check.
