# Cognitive Trails

Cognitive Trails is a passive personal intelligence pipeline. It ingests Chrome history, uploaded AI chat exports, and an Obsidian vault; classifies recurring research activity, updates a markdown wiki, and generates a weekly psychological mirror email.

## Project Layout

This repository root is the project root. The system writes state and generated artifacts directly into:

- `config.yaml`
- `main.py`
- `collectors/`
- `pipeline/`
- `prompts/`
- `state/`
- `wiki/`
- `inbox/`
- `logs/`
- `tests/`

## Setup

1. Run `python3 setup.py`
2. Edit `config.yaml`
3. Make sure a local OpenAI-compatible server is running for Gemma 3 12B.
   The default config assumes Ollama at `http://localhost:11434/v1`.
4. Set the required environment variables:
   - `OPENAI_API_KEY`
   - `MIND_MIRROR_SMTP_PASSWORD`
5. Drop any Claude or ChatGPT exports into `inbox/`
6. Run `python3 main.py`

## Model Routing

- Pass 1, per-event/conversation summarization and topic extraction: local `gemma3:12b`
- Pass 2, wiki page creation and updates: local `gemma3:12b`
- Pass 3, mirror analysis and weekly email composition: `gpt-5.4`

The local model path is configured as an OpenAI-compatible endpoint so the app can talk to Ollama or another compatible local server without changing pipeline code.

## Analysis Flow

The analyze stage now runs as an event-first pipeline:

1. Each unprocessed event or conversation is summarized into a short paragraph.
2. Each summary is tagged with 1-4 durable research topics.
3. Topics are rebuilt from the aggregated per-event tags, so recurrence emerges from repeated tagging rather than one global synthesis guess.
4. Wiki pages are then written from the grouped event sets for each topic.

This keeps topic assignment closer to the source evidence and is more robust than a single corpus-wide extraction pass.

## Local Gemma Setup

Default `config.yaml` uses:

```yaml
llm:
  local:
    provider: "openai_compatible"
    model: "gemma3:12b"
    base_url: "http://localhost:11434/v1"
    api_key_env: ""
  mirror:
    provider: "openai"
    model: "gpt-5.4"
    api_key_env: "OPENAI_API_KEY"
    base_url: ""
```

If you use Ollama, the usual flow is:

1. Install Ollama.
2. Pull the model with `ollama pull gemma3:12b`.
3. Make sure Ollama is serving on `http://localhost:11434`.
4. Leave `llm.local.base_url` as `http://localhost:11434/v1`.

If you use a different local server, keep `provider: "openai_compatible"` and change only `base_url` and `model`.

## CLI

- `python3 main.py`
  Runs the full pipeline: collect, analyze, wiki, email.
- `python3 main.py --stage collect`
  Runs only collection.
- `python3 main.py --stage analyze`
  Runs only analysis.
- `python3 main.py --stage wiki`
  Runs only wiki writing.
- `python3 main.py --stage email`
  Runs only weekly email sending.
- `python3 main.py --stage collect --source chrome`
  Runs only the Chrome collector.
- `python3 main.py --stage collect --source chat`
  Runs only the chat export collector.
- `python3 main.py --stage collect --source obsidian`
  Runs only the Obsidian collector.
- `python3 main.py --force-mirror`
  Forces the weekly mirror pass and email send logic even if today is not the scheduled day.
- `python3 main.py --reprocess-from 2025-01-01`
  Marks events on or after that date for reanalysis during the analyze stage.
- `python3 main.py --dry-run`
  Executes the pipeline without mutating files, the state database, or email delivery.
- `python3 main.py --verbose`
  Mirrors INFO logs to stdout in addition to error output.

## Chat Exports

Drop exported `.json` or `.zip` files into `inbox/`. On successful processing:

- the file is hashed and recorded in `processed_exports`
- only new conversations are inserted
- the original file is moved into `inbox/processed/` with a timestamp suffix

## System Health

Every non-dry run writes a record to the `runs` table. You can inspect recent runs with:

```bash
sqlite3 state/cognitive_trails.db "SELECT id, datetime(started_at, 'unixepoch') AS started, status, events_collected, events_analyzed, wiki_pages_updated, error_message FROM runs ORDER BY id DESC LIMIT 10;"
```

If the database cannot be opened, the app treats that as a critical failure and prints reset guidance.

## Resetting Collector State

Reset only the collector you need instead of deleting the whole database.

Clear Chrome's last-seen marker:

```bash
sqlite3 state/cognitive_trails.db "DELETE FROM collector_state WHERE source = 'chrome';"
```

Clear Obsidian mtime state:

```bash
sqlite3 state/cognitive_trails.db "DELETE FROM collector_state WHERE source = 'obsidian';"
```

Clear chat collector last-run state:

```bash
sqlite3 state/cognitive_trails.db "DELETE FROM collector_state WHERE source = 'chat';"
```

If you need to reprocess a chat export file, remove its hash record as well:

```bash
sqlite3 state/cognitive_trails.db "DELETE FROM processed_exports WHERE filename LIKE 'claude_export%';"
```

If you need to reanalyze existing events without recollecting them:

```bash
sqlite3 state/cognitive_trails.db "UPDATE events SET processed = 0 WHERE timestamp >= strftime('%s', '2025-01-01');"
```

## Tests

- `pytest tests/`
- `pytest tests/test_collectors.py`
- `pytest tests/test_dedup.py`
- `pytest tests/test_pipeline.py`
- `pytest tests/ --cov=. --cov-report=term-missing`
