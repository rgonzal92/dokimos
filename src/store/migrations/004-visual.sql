CREATE TRIGGER visual_observation BEFORE INSERT ON run_events
WHEN (json_type(new.event,'$.diff_path') IS NOT NULL OR
      json_type(new.event,'$.changed_pixels') IS NOT NULL) AND NOT coalesce((
    json_extract(new.event,'$.kind')='observation'
    AND json_type(new.event,'$.dimension_mismatch') IS NULL
    AND json_type(new.event,'$.visual_gap') IS NULL
    AND json_type(new.event,'$.diff_path')='text'
    AND json_type(new.event,'$.total_pixels')='integer'
    AND json_type(new.event,'$.changed_pixels')='integer'
    AND json_extract(new.event,'$.total_pixels')>0
    AND json_extract(new.event,'$.changed_pixels') BETWEEN 0 AND json_extract(new.event,'$.total_pixels')
    AND json_type(new.event,'$.changed_bbox')=CASE json_extract(new.event,'$.changed_pixels')
        WHEN 0 THEN 'null' ELSE 'object' END
    AND length(json_extract(new.event,'$.before_sha256'))=64
    AND length(json_extract(new.event,'$.after_sha256'))=64
    AND length(json_extract(new.event,'$.diff_sha256'))=64
),0) BEGIN
    SELECT RAISE(ABORT, 'Invalid visual comparison');
END;
