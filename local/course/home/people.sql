-- Run only on the separate, verified PostgreSQL copies. No lesson text, email or name.
-- Daily Drill creates waiting accounts before a decision, with no state field.
BEGIN READ ONLY;
SET LOCAL statement_timeout = '10s';
SELECT coalesce(json_agg(json_build_array(path, person->>'key',
       CASE WHEN person ? 'state' THEN person->>'state' ELSE 'waiting' END)
       ORDER BY path), '[]'::json)
FROM (
    SELECT path, body::jsonb AS person
    FROM drill.docs
    WHERE owner = 'local' AND path LIKE '/people/%'
    LIMIT 10001
) AS roster;
COMMIT;
