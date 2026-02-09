# NEUROHACK — Long-Form Conversational Memory System

> Deterministic · Auditable · Real-Time · 1,000+ Turns

A production-grade memory system for AI agents where information introduced at turn 1 correctly influences behavior at turn 1,000 — without replaying the conversation and without growing the prompt.

## Quick Start

```bash
# 1. Clone and enter
git clone <your-repo-url>
cd neurohack

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure
cp config/settings.yaml.example config/settings.yaml
# Add your LLM API key to config/settings.yaml

# 4. Run the demo
bash run_demo.sh
```

## What You'll See

The demo runs a 100-turn conversation showcasing four scenarios:

1. **Long-range recall** — Preference set at turn 1, correctly applied at turn 50+
2. **Supersession** — User changes preference mid-conversation, old value never resurfaces
3. **Temporal expiration** — "Call me tomorrow" stored with absolute timestamp, excluded after date passes
4. **Flat token budget** — Injected token count printed at every turn, never exceeds 800

## Architecture

```
User Message
    │
    ├──► RESPONSE PATH (latency-critical)
    │    Intent Classify → Retrieve (4-level) → Inject (800 tok cap) → LLM → Response
    │
    └──► WRITE PATH (async)
         Rule Gate → LLM Structure → Time Resolve → Conflict Check → DB Write
```

## Project Structure

```
neurohack/
├── README.md
├── requirements.txt
├── run_demo.sh
├── run_demo.ipynb
├── config/
│   ├── settings.yaml.example
│   └── settings.yaml
├── core/
│   ├── models.py          # Memory schema (SQLAlchemy)
│   ├── database.py        # DB init & connection
│   ├── rule_gate.py       # Deterministic extraction classifier
│   ├── structurer.py      # LLM structuring (post-gate only)
│   ├── temporal.py        # Time resolution & garbage collector
│   ├── retrieval.py       # 4-level precedence chain + token budget
│   ├── injection.py       # Memory → behavioral directive formatter
│   ├── conflict.py        # Supersession & contradiction detection
│   ├── buffer.py          # Write-ahead buffer
│   └── dead_letter.py     # Failed extraction logging
├── pipeline/
│   ├── response_path.py   # Latency-critical response pipeline
│   └── write_path.py      # Async memory write pipeline
├── demo/
│   ├── sample_conversations.json
│   ├── scenarios.py        # Scenario runner
│   └── visualizer.py       # Memory state printer
├── tests/
│   ├── test_rule_gate.py
│   ├── test_temporal.py
│   ├── test_retrieval.py
│   ├── test_supersession.py
│   ├── test_conflict.py
│   └── test_e2e.py
├── evaluation/
│   ├── metrics.py          # Recall, accuracy, latency
│   └── report.py           # Generate quantitative results
└── docs/
    └── neurohack_framework.docx
```

## Tech Stack

- **Python 3.11+**
- **SQLite** — Zero-setup relational store (source of truth)
- **SQLAlchemy** — ORM for schema + queries
- **FAISS** — Local vector index (fallback only)
- **LLM API** — Swappable via config (OpenAI / Anthropic / Groq / Ollama)

## Design Principles

1. **Determinism over cleverness** — Rule gate, not LLM, decides what to store
2. **Correctness over recall** — Better to miss a memory than surface a wrong one
3. **Explicit rules over probabilistic behavior** — Every decision is auditable
4. **Bounded resources** — 800-token injection cap at turn 10 and turn 10,000
5. **Vector search is a pointer, not a source** — IDs only, validated against DB

## License

MIT
