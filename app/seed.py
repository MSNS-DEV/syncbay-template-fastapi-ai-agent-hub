"""The "Getting started" document every new account receives (SEED_DEMO_DATA=true)."""

from __future__ import annotations

import hashlib
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Document

GETTING_STARTED = """# Getting started with the AI Agent Hub

This document was added to your account so you can try the chat right away. Ask
"How do I use Ollama?" or "Which file types can I upload?" and the answer will cite it.

## Uploading documents

Upload .txt, .md or .pdf files from the Documents panel. Each file can be up to the size shown
under the upload button. After the upload the document is queued, then processed: the text is
split into chunks of about 800 tokens with some overlap, every chunk is turned into an
embedding vector and stored in PostgreSQL with pgvector. When the status shows "ready" the
document is searchable. Scanned PDFs without a text layer cannot be read.

## Asking questions

Start a chat and ask a question in plain language. The app finds the passages of your own
documents that are closest to the question, sends them to the language model and streams the
answer back word by word. Every answer lists its sources; click a source chip to read the
passage it came from. If no document matches, the assistant says so instead of guessing.

## Privacy

Documents and chats belong to your account only. Other users can never search or read them.
Deleting a document removes all of its chunks, so it is no longer used in answers.

## Using another model provider

The app works with any OpenAI-compatible API. Set LLM_BASE_URL, LLM_API_KEY, LLM_CHAT_MODEL
and LLM_EMBED_MODEL. For Ollama on your own machine use LLM_BASE_URL=http://localhost:11434/v1,
any non-empty LLM_API_KEY, a chat model such as llama3.2 and the embedding model
nomic-embed-text with EMBED_DIMENSIONS=768. Groq offers fast chat models but no embeddings:
point EMBED_BASE_URL and EMBED_API_KEY at another provider (OpenAI, Together or Ollama) for
the embeddings.
"""


def add_getting_started(db: AsyncSession, user_id: uuid.UUID) -> uuid.UUID:
    data = GETTING_STARTED.encode()
    document = Document(
        id=uuid.uuid4(),
        user_id=user_id,
        title="Getting started",
        filename="getting-started.md",
        content_type="text/markdown",
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        text=GETTING_STARTED,
        status="queued",
        chunk_count=0,
    )
    db.add(document)
    return document.id
