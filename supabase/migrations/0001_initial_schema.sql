-- Initial DICE persistence schema for Supabase PostgreSQL.
-- Stores user-scoped research sessions, monotonic event logs, and command idempotency records.

CREATE TABLE IF NOT EXISTS research_sessions (
    request_id TEXT PRIMARY KEY,
    user_id UUID NOT NULL,
    query TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'text',
    state TEXT NOT NULL,
    active_source_id TEXT,
    sources JSONB NOT NULL DEFAULT '[]'::jsonb,
    highlights JSONB NOT NULL DEFAULT '[]'::jsonb,
    notes JSONB NOT NULL DEFAULT '[]'::jsonb,
    citations JSONB NOT NULL DEFAULT '[]'::jsonb,
    validation JSONB NOT NULL DEFAULT '{}'::jsonb,
    error TEXT,
    last_event_seq BIGINT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS research_events (
    id BIGSERIAL PRIMARY KEY,
    request_id TEXT NOT NULL REFERENCES research_sessions(request_id) ON DELETE CASCADE,
    user_id UUID NOT NULL,
    seq BIGINT NOT NULL,
    event_type TEXT NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (request_id, seq)
);

CREATE TABLE IF NOT EXISTS processed_commands (
    user_id UUID NOT NULL,
    command_id TEXT NOT NULL,
    request_id TEXT,
    command_type TEXT NOT NULL,
    response_payload JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, command_id)
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_research_sessions_user_updated
    ON research_sessions (user_id, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_research_sessions_active_state
    ON research_sessions (state)
    WHERE state IN ('discovering', 'awaiting_review', 'reviewing');

CREATE INDEX IF NOT EXISTS idx_research_events_request_seq
    ON research_events (request_id, seq);

CREATE INDEX IF NOT EXISTS idx_processed_commands_created_at
    ON processed_commands (created_at);

-- Row Level Security (strict per-user isolation for Supabase PostgREST / direct client access)
ALTER TABLE research_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE research_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE processed_commands ENABLE ROW LEVEL SECURITY;

-- research_sessions policies
CREATE POLICY research_sessions_select_own ON research_sessions
    FOR SELECT
    USING (auth.uid() = user_id);

CREATE POLICY research_sessions_insert_own ON research_sessions
    FOR INSERT
    WITH CHECK (auth.uid() = user_id);

CREATE POLICY research_sessions_update_own ON research_sessions
    FOR UPDATE
    USING (auth.uid() = user_id)
    WITH CHECK (auth.uid() = user_id);

CREATE POLICY research_sessions_delete_own ON research_sessions
    FOR DELETE
    USING (auth.uid() = user_id);

-- research_events policies
CREATE POLICY research_events_select_own ON research_events
    FOR SELECT
    USING (auth.uid() = user_id);

CREATE POLICY research_events_insert_own ON research_events
    FOR INSERT
    WITH CHECK (auth.uid() = user_id);

CREATE POLICY research_events_update_own ON research_events
    FOR UPDATE
    USING (auth.uid() = user_id)
    WITH CHECK (auth.uid() = user_id);

CREATE POLICY research_events_delete_own ON research_events
    FOR DELETE
    USING (auth.uid() = user_id);

-- processed_commands policies
CREATE POLICY processed_commands_select_own ON processed_commands
    FOR SELECT
    USING (auth.uid() = user_id);

CREATE POLICY processed_commands_insert_own ON processed_commands
    FOR INSERT
    WITH CHECK (auth.uid() = user_id);

CREATE POLICY processed_commands_update_own ON processed_commands
    FOR UPDATE
    USING (auth.uid() = user_id)
    WITH CHECK (auth.uid() = user_id);

CREATE POLICY processed_commands_delete_own ON processed_commands
    FOR DELETE
    USING (auth.uid() = user_id);
