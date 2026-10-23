-- 002_seed_defaults.sql — Default fusion configuration per BACKEND_SCHEMA.md §8.2
INSERT INTO fusion_configs
  (id, version, a_review, a_high, b_review, b_high, max_missing_fraction, origin, notes, is_active, created_at)
VALUES
  (1, 1, 0.5, 0.8, 0.95, 0.99, 0.5, 'default',
   'A14 placeholder thresholds; not calibrated', 1, strftime('%Y-%m-%dT%H:%M:%SZ','now'));
