-- name: for_run
SELECT misconception.pattern, misconception.explanation, observation.question_index
FROM learning_misconceptions AS misconception
JOIN learning_observations AS observation
  ON observation.observation_id = misconception.observation_id
WHERE observation.run_ref = :run_ref
ORDER BY observation.question_index;

-- name: create
INSERT OR IGNORE INTO learning_misconceptions(
    misconception_id, observation_id, course_id, pattern, explanation, evidence,
    model, prompt_version)
VALUES(:misconception_id, :observation_id, :course_id, :pattern, :explanation,
:evidence, :model, :prompt_version);

-- name: summary
SELECT
    misconception.pattern,
    observation.topic,
    observation.capability,
    count(*) AS count,
    max(misconception.created_at) AS last_seen,
    (
        SELECT latest.explanation
        FROM learning_misconceptions AS latest
        JOIN learning_observations AS latest_observation
          ON latest_observation.observation_id = latest.observation_id
        WHERE latest_observation.course_id = :course_id
          AND latest.pattern = misconception.pattern
          AND lower(latest_observation.topic) = lower(observation.topic)
          AND latest_observation.capability = observation.capability
        ORDER BY latest.created_at DESC
        LIMIT 1
    ) AS example
FROM learning_misconceptions AS misconception
JOIN learning_observations AS observation
  ON observation.observation_id = misconception.observation_id
WHERE misconception.course_id = :course_id
GROUP BY misconception.pattern, observation.topic, observation.capability
ORDER BY count DESC, last_seen DESC
LIMIT 40;
