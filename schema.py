"""Database schema for Cognitive Trails."""

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    external_id TEXT,
    content_hash TEXT NOT NULL,
    timestamp INTEGER NOT NULL,
    collected_at INTEGER NOT NULL,
    raw_content TEXT NOT NULL,
    processed INTEGER DEFAULT 0,
    UNIQUE(source, content_hash)
);

CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    slug TEXT NOT NULL UNIQUE,
    first_seen INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    wiki_path TEXT,
    event_count INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS event_topics (
    event_id INTEGER REFERENCES events(id),
    topic_id INTEGER REFERENCES topics(id),
    PRIMARY KEY (event_id, topic_id)
);

CREATE TABLE IF NOT EXISTS event_summaries (
    event_id INTEGER PRIMARY KEY REFERENCES events(id),
    summary TEXT NOT NULL,
    generated_at INTEGER NOT NULL,
    model TEXT,
    skipped_reason TEXT
);

CREATE TABLE IF NOT EXISTS event_topic_tags (
    event_id INTEGER REFERENCES events(id),
    topic_name TEXT NOT NULL,
    topic_slug TEXT NOT NULL,
    evidence TEXT,
    rank INTEGER DEFAULT 0,
    PRIMARY KEY (event_id, topic_slug)
);

CREATE TABLE IF NOT EXISTS topic_relationships (
    topic_a INTEGER REFERENCES topics(id),
    topic_b INTEGER REFERENCES topics(id),
    relationship_note TEXT,
    strength INTEGER DEFAULT 1,
    PRIMARY KEY (topic_a, topic_b)
);

CREATE TABLE IF NOT EXISTS mirror_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    week_start INTEGER NOT NULL,
    generated_at INTEGER NOT NULL,
    email_sent INTEGER DEFAULT 0,
    content TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at INTEGER NOT NULL,
    finished_at INTEGER,
    status TEXT,
    events_collected INTEGER DEFAULT 0,
    events_analyzed INTEGER DEFAULT 0,
    wiki_pages_updated INTEGER DEFAULT 0,
    error_message TEXT
);

CREATE TABLE IF NOT EXISTS collector_state (
    source TEXT PRIMARY KEY,
    last_run_at INTEGER,
    last_event_timestamp INTEGER,
    metadata TEXT
);

CREATE TABLE IF NOT EXISTS processed_exports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    file_hash TEXT NOT NULL UNIQUE,
    processed_at INTEGER NOT NULL,
    conversation_count INTEGER,
    new_conversations INTEGER
);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    title TEXT,
    started_at INTEGER,
    message_count INTEGER,
    raw_content TEXT NOT NULL
);
"""
