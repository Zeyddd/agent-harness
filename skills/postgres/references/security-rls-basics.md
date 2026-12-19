---
title: Enable Row Level Security for Multi-Tenant Data
impact: CRITICAL
impactDescription: Database-enforced tenant isolation, prevent data leaks
tags: rls, row-level-security, multi-tenant, security
---

## Enable Row Level Security for Multi-Tenant Data

Row Level Security (RLS) enforces data access at the database level, ensuring users only see their own data.

**Incorrect (application-level filtering only):**

```sql
-- Relying only on application to filter
select * from orders where user_id = $current_user_id;

-- Bug or bypass means all data is exposed!
select * from orders;  -- Returns ALL orders
```

**Correct (database-enforced RLS):**

```sql
-- Enable RLS on the table
alter table orders enable row level security;

-- Create policy for users to see only their orders
create policy orders_user_policy on orders
  for all
  using (user_id = nullif(current_setting('app.current_user_id', true), '')::bigint);  -- unset → no rows

-- Force RLS even for table owners
alter table orders force row level security;

-- Trusted middleware sets the context per transaction, from the authenticated session
begin;
select set_config('app.current_user_id', '123', true);  -- true = transaction-local
select * from orders;  -- Only returns orders for user 123
commit;
```

Any role can set a custom setting, so this pattern is only safe when callers cannot run their own SQL on the connection. Never use plain `set` (session-wide): a pooled connection keeps the previous user's value. Superusers and `BYPASSRLS` roles always bypass RLS; `force` only affects the table owner. Run the app as a non-owner role without `BYPASSRLS`, and test two tenants on the same pooled connection as that role.

Policy for authenticated role:

```sql
create policy orders_user_policy on orders
  for all
  to authenticated
  using (user_id = auth.uid());
```

Reference: [Row Level Security](https://supabase.com/docs/guides/database/postgres/row-level-security)
