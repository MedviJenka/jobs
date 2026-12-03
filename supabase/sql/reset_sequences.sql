-- After copying rows with explicit ids, move each identity sequence past the highest id.
SELECT setval(pg_get_serial_sequence('public.jobs', 'id'), GREATEST((SELECT MAX(id) FROM public.jobs), 1));
SELECT setval(pg_get_serial_sequence('public.applications', 'id'), GREATEST((SELECT MAX(id) FROM public.applications), 1));
SELECT setval(pg_get_serial_sequence('public.events', 'id'), GREATEST((SELECT MAX(id) FROM public.events), 1));
