-- Least-privilege login for the jobhunter app: row access to its own tables only. No DDL, no other schemas.
-- The password is set out of band (never in a migration file); see CLAUDE.md.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'jobhunter_app') THEN
    CREATE ROLE jobhunter_app LOGIN NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
  END IF;
END $$;

GRANT USAGE ON SCHEMA public TO jobhunter_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.jobs, public.scores, public.applications, public.events TO jobhunter_app;
GRANT SELECT ON public.sent_applications TO jobhunter_app;
GRANT USAGE, SELECT ON SEQUENCE public.jobs_id_seq, public.applications_id_seq, public.events_id_seq TO jobhunter_app;

-- RLS stays on (the public API keys still see nothing); this role gets every row of these tables.
DROP POLICY IF EXISTS jobhunter_app_all ON public.jobs;
DROP POLICY IF EXISTS jobhunter_app_all ON public.scores;
DROP POLICY IF EXISTS jobhunter_app_all ON public.applications;
DROP POLICY IF EXISTS jobhunter_app_all ON public.events;
CREATE POLICY jobhunter_app_all ON public.jobs FOR ALL TO jobhunter_app USING (true) WITH CHECK (true);
CREATE POLICY jobhunter_app_all ON public.scores FOR ALL TO jobhunter_app USING (true) WITH CHECK (true);
CREATE POLICY jobhunter_app_all ON public.applications FOR ALL TO jobhunter_app USING (true) WITH CHECK (true);
CREATE POLICY jobhunter_app_all ON public.events FOR ALL TO jobhunter_app USING (true) WITH CHECK (true);

ALTER ROLE jobhunter_app SET statement_timeout = '2min';
