-- The demo's readings end yesterday whenever they are seeded (the film asks about 「昨天」): every reading
-- timestamp (columns ts and read_at) moves by whole days so the latest falls on current_date - 1.
-- seed-onto runs it with PGTZ set to the deployment's zone; when the data already ends yesterday nothing changes.
DO $$
DECLARE
  col record;
  latest date;
  found date;
  days integer;
BEGIN
  FOR col IN SELECT table_name, column_name FROM information_schema.columns
             WHERE table_schema = 'public' AND column_name IN ('ts', 'read_at')
               AND data_type LIKE 'timestamp%' LOOP
    EXECUTE format('SELECT max(%I)::date FROM %I', col.column_name, col.table_name) INTO found;
    IF found IS NOT NULL AND (latest IS NULL OR found > latest) THEN
      latest := found;
    END IF;
  END LOOP;
  IF latest IS NULL THEN
    RETURN;
  END IF;
  days := (current_date - 1) - latest;
  IF days = 0 THEN
    RETURN;
  END IF;
  FOR col IN SELECT table_name, column_name FROM information_schema.columns
             WHERE table_schema = 'public' AND column_name IN ('ts', 'read_at')
               AND data_type LIKE 'timestamp%' LOOP
    EXECUTE format('UPDATE %I SET %I = %I + make_interval(days => %s)', col.table_name, col.column_name,
                   col.column_name, days);
  END LOOP;
  RAISE NOTICE 'demo readings moved by % day(s)', days;
END $$;
