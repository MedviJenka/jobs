-- Security hardening found by `supabase db advisors` and a grants review.

-- Supabase's auto-RLS event-trigger function was callable over /rest/v1/rpc by anon and signed-in users.
-- Event triggers fire without an EXECUTE check, so revoking it does not stop RLS being auto-enabled.
REVOKE EXECUTE ON FUNCTION public.rls_auto_enable() FROM PUBLIC, anon, authenticated;

-- The id sequences were still usable by the public API roles.
REVOKE ALL ON SEQUENCE public.jobs_id_seq, public.applications_id_seq, public.events_id_seq FROM anon, authenticated;

-- Anything created later in public (by postgres, i.e. migrations) is not exposed to the API roles by default.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE ALL ON TABLES FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE ALL ON SEQUENCES FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM PUBLIC, anon, authenticated;
