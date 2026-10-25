-- 003_seed_llm_sources.sql — Seed available LLM sources per TRD §10, BACKEND_SCHEMA §2.1
INSERT INTO llm_sources
  (name, kind, provider, model_id, base_url, created_at)
VALUES
  ('gemini', 'commercial', 'google', 'gemini-2.5-flash',
   'https://generativelanguage.googleapis.com/v1beta/openai/',
   strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
  ('gemma', 'open_source', 'google', 'gemma-4-31b-it',
   'https://generativelanguage.googleapis.com/v1beta/openai/',
   strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
