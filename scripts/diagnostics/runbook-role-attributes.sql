-- One boolean for the role this read-only session connects as: whether it is a superuser.
-- No role name or other attribute is returned.
-- is_superuser
select rolsuper as is_superuser from pg_roles where rolname = current_user;
