# Configuration

Settings live in the Supabase table `blue.config`; secrets stay in the environment.

| Where | What |
| --- | --- |
| `.env` / `blue-app-secrets` | `TG_API_ID`, `TG_API_HASH`, `TG_SESSION`, `HISTORY_CLONE_DB_PATH`, `LOG_LEVEL`, `CONFIG_DATABASE_URL` |
| `blue.config` | everything below |

A key in the table overrides the environment variable of the same name. Without
`CONFIG_DATABASE_URL` only the environment is used.

## Changing a setting

Edit the table in the Supabase dashboard (schema `blue`) or with SQL. `value` is JSON:

```sql
insert into blue.config (key, value) values ('TCE_SIGNAL_TARGET', '"@your_tce_bot"')
on conflict (key) do update set value = excluded.value;
```

| Key | Example |
| --- | --- |
| `SIGNAL_SOURCE_IDS` | `[-1006047570088]` |
| `TCE_SIGNAL_TARGET` | `"@your_tce_bot"` |
| `FORWARD_SOURCE_IDS` | `[-1001404005753, -1001685845137]` |
| `FORWARD_ROUTE_MAP` | `{"-1001685845137": "-1006047570088"}` |
| `KNOWLEDGE_SOURCE_IDS`, `KNOWLEDGE_KEYWORDS` | `[-100123]`, `["fed", "cpi"]` |
| `TRADING_SOURCE_ID`, `TRADING_TARGET_ID`, `KNOWLEDGE_TARGET_ID`, `GENERAL_FORWARD_ID` | `-100123` |
| `ENABLE_HISTORY_CLONE`, `HISTORY_CLONE_DRY_RUN` | `false` |
| `HISTORY_CLONE_SOURCE_IDS` | `[-100123]` |
| `HISTORY_CLONE_MIN_DELAY_SECONDS`, `HISTORY_CLONE_MAX_DELAY_SECONDS` | `2`, `4` |

Blue applies a change within 30 seconds and logs `CONFIG_LOADED`. The `HISTORY_CLONE` settings
only take effect at the next start. If the table is unreachable or a row is invalid, Blue keeps
the last good settings and logs `CONFIG_REFRESH_FAILED`; at start it stops instead.

## One-time setup

1. Apply the migration `blue_config` from TCE-dashboard, which owns the Supabase migrations.
2. In the Supabase SQL editor, give the read-only login a password of its own:

   ```sql
   alter role blue_worker password '<long random password, letters and digits>';
   ```

3. Set in `.env`, with the session pooler host from the Supabase "Connect" dialog:

   ```dotenv
   CONFIG_DATABASE_URL=postgresql://blue_worker.<project-ref>:<password>@<pooler-host>:5432/postgres?sslmode=require
   ```
