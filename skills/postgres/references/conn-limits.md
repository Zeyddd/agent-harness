---
title: Set Appropriate Connection Limits
impact: CRITICAL
impactDescription: Prevent database crashes and memory exhaustion
tags: connections, max-connections, limits, stability
---

## Set Appropriate Connection Limits

Too many connections exhaust memory and degrade performance. Set limits based on available resources.

**Incorrect (unlimited or excessive connections):**

```sql
-- Default max_connections = 100, but often increased blindly
show max_connections;  -- 500 (way too high for 4GB RAM)

-- Each connection uses 1-3MB RAM
-- 500 connections * 2MB = 1GB just for connections!
-- Out of memory errors under load
```

**Correct (calculate based on resources):**

```sql
-- Formula: max_connections = (RAM in MB / 5MB per connection) - reserved
-- For 4GB RAM: (4096 / 5) - 10 = ~800 theoretical max
-- But practically, 100-200 is better for query performance

-- Recommended settings for 4GB RAM
alter system set max_connections = 100;

-- Also set work_mem appropriately. It is a per-operation limit, not a
-- per-connection cap: one query can run several sorts and hashes at once,
-- each parallel worker gets its own allowance, and hash operations can use
-- work_mem * hash_mem_multiplier, so total use can be many times
-- work_mem * active connections.
alter system set work_mem = '8MB';  -- 8MB * 100 connections = 800MB for one operation each
```

Size `work_mem` from the measured concurrent workload (for example temp-file spills: `temp_blks_written` in `pg_stat_statements`, or `log_temp_files`), not from `max_connections` alone.

Monitor connection usage:

```sql
select count(*), state from pg_stat_activity group by state;
```

Reference: [Database Connections](https://supabase.com/docs/guides/platform/performance#connection-management)
