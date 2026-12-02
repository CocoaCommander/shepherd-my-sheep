-- ============================================================
-- Shepherd My Sheep — Milestone display names
-- ============================================================
--
-- The web used to map the four V001 seed names (lowercase) to labels of
-- its own. Since V013 it shows Milestone.name as stored, so the seeds are
-- renamed to the case people should read.
--
-- Only a live milestone still named exactly as seeded is renamed: a name
-- someone has changed through the Edit milestones page wins, and a deleted
-- one is left as it was. Rerunning this changes nothing.

SET lock_timeout = '5s';
SET statement_timeout = '60s';

UPDATE milestone AS m
SET name = v.display_name
FROM (
    VALUES
    ('baptised', 'Baptised'),
    ('joined small group', 'Joined small group'),
    ('serving', 'Serving'),
    ('leading', 'Leading')
) AS v (seed_name, display_name)
WHERE
    m.name = v.seed_name
    AND m.deleted_at IS NULL;
