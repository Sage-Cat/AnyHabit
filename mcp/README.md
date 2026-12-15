# AnyHabit MCP

Official-style MCP adapter for AnyHabit's existing REST API.

The server is intentionally a thin layer:

```text
AI client -> MCP -> AnyHabit MCP -> AnyHabit REST API
```

It never talks directly to SQLite.

## Configuration

There is **no `mcp/.env`**. Configuration lives in the repository root:

```text
AnyHabit/.env
```

Copy the root example once:

```bash
cp .env.example .env
```

Then set at least:

```env
ANYHABIT_MCP_URL=http://127.0.0.1
ANYHABIT_MCP_TOKEN=ahb_your_token
```

Create the token in AnyHabit under **Settings -> Developer**. A dedicated token
named `MCP` is recommended.

Existing process environment variables override values loaded from the root
`.env`, so MCP clients can still inject their own configuration.

## Install

```bash
cd mcp
uv sync
```

## Test with MCP Inspector TUI

Because the server automatically loads `../.env`, this is enough:

```bash
npx @modelcontextprotocol/inspector --tui -- uv run mcp run server.py
```

If you do not want to edit `.env`, pass values directly:

```bash
npx @modelcontextprotocol/inspector --tui \
  -e ANYHABIT_MCP_URL=http://127.0.0.1 ANYHABIT_MCP_TOKEN=ahb_your_token \
  -- \
  uv run mcp run server.py
```

## stdio for local AI clients

`mcp.json.example` shows the normal local configuration. The AI client launches
the process and communicates over stdin/stdout.

The MCP server itself loads AnyHabit settings from the root `.env`, so the MCP
client config does not need to contain the API token.

## Streamable HTTP

For a deployed/remote MCP endpoint, run the file directly instead of through
`mcp run`:

```env
ANYHABIT_MCP_TRANSPORT=streamable-http
ANYHABIT_MCP_HOST=127.0.0.1
ANYHABIT_MCP_PORT=8001
ANYHABIT_MCP_PATH=/mcp
```

Then:

```bash
uv run python server.py
```

The endpoint is then:

```text
http://127.0.0.1:8001/mcp
```

`docker-compose.mcp.example.yml` contains a service example that talks directly
to `backend:8000`.

## Tools

### System/account
- `health_check`
- `get_current_user`
- `update_preferences`

### Trackers
- `list_trackers`
- `search_trackers`
- `get_tracker`
- `get_tracker_bundle`
- `get_tracker_analytics`
- `create_tracker`
- `update_tracker`
- `start_tracker`
- `stop_tracker`
- `archive_tracker`
- `unarchive_tracker`
- `record_relapse`
- `delete_tracker`

### Logs
- `list_logs`
- `log_progress`
- `update_log`
- `delete_log`

### Journal
- `list_journal_entries`
- `add_journal_entry`
- `update_journal_entry`
- `delete_journal_entry`

### Dashboard
- `get_dashboard_summary`
- `get_recent_activity`
- `get_dashboard_home`
- `save_dashboard_home`

### Groups
- `list_groups`
- `get_group`
- `list_group_members`
- `create_group`
- `join_group`
- `rename_group`
- `rotate_group_join_code`
- `leave_group`
- `remove_group_member`
- `delete_group`

### Habit cultivation
- `get_cultivation_overview`
- `list_cultivated_habits`
- `get_cultivated_habit`
- `get_habit_days`
- `get_cultivation_rank`
- `get_cultivation_stats`
- `get_cultivation_progress`
- `get_cultivation_vocabulary`
- `export_cultivation`
- `log_sleep`
- `mark_habit_day`
- `get_habit_timers`
- `start_habit_timer`
- `pause_habit_timer`
- `set_habit_timer_total`
- `confirm_habit_timer`
- `set_habit_timer_check`
- `start_minimum_mode`
- `end_minimum_mode`
- `create_cultivated_habit`
- `change_habit_passport`
- `change_habit_stage`
- `change_habit_level`
- `start_new_attempt`
- `archive_cultivated_habit`
- `unarchive_cultivated_habit`

Recording facts (sleep, day marks) works directly; a day off can be marked
ahead as an exception. Creating a passport,
changing its goals or criteria, moving a stage or a level by hand and starting or ending minimum
mode (which changes what counts as success) take `user_confirmed=true`, which
the agent may pass only after the user approved that exact change; the API
also refuses such changes from a token without `confirmed_by_user`, and a
read-only token cannot write at all. Every change is appended to the passport history with
its reason. Stages move by themselves once the passport's criteria are met;
each move is listed in the habit's `stage_changes`. A passport may hold a ladder
of `levels` (with `current_level`; a sleep level may set `bed_by`). Moving up is
allowed only for an integrated habit and starts formation of the new level
while the rank keeps counting the previous one; a quit habit's rung with
`streak_days` is reached by itself after that many days in a row without a
relapse (manual up onto it is refused, a manual level change restarts the count); moving down needs level 2 or higher and returns to the
lower level, into stabilization after a failed attempt. A failed formation attempt
(`attempt.failed_on`) needs the user's decision: `start_new_attempt` on level 1,
`change_habit_level` down above it. Ranks count integrated habits per level
(`rank_level`); the habit shows `ladder` and `level_changes`. Pausing a habit's tracker
(`stop_tracker`) pauses the habit (`paused`): its days are not judged, its stage and
formation deadline stand still and it leaves the rank until `start_tracker` resumes it;
its criteria then count from that day (a failed attempt stays failed). A yes/no habit
whose goal `done_by` is from 12:00 on is done for the evening before when it is
logged after midnight and before 06:00 (judged by that evening's passport; a deadline
before 06:00 is after midnight): that day shows `first_next_day`, and the tracker's
own day runs from 06:00 to 06:00. A passport may set `weekdays` (1 is Monday, 7 is
Sunday): the days a record is expected. Set `strict_weekdays: true` in a passport version
to evaluate only those days from its effective date. The flag defaults to `false`.
Days outside that version's schedule show as `off_schedule`. Logs and manual marks are
retained, and evaluation windows, formation deadlines and streaks skip those days.
`today.pending` is true while an active, not paused habit (not a quit one)
expected on `today.pending_for` has no record for it; before 06:00 an evening habit still
waits for the evening before. An accumulating habit counted in minutes or hours has a
timer (`get_habit_timers`): a pause writes the run to that day's record, at the day's goal
it stops by itself and the day is done, and a run never goes past the day's end.
`update_preferences(day_start_hour=…)` (0–6, default 0) moves the day's start: a log
before that hour counts for the day before and a timer runs until it; a night keeps the
morning it ends on, and an evening habit still waits until 06:00.
`set_habit_timer_total` sets the day's total (the slider in the web UI); below the goal the
day is not done again. With `set_habit_timer_check` a running timer asks every so many
minutes whether the user still works (`check_at`); unanswered by `check_answer_by`, the run
stops and counts only up to the question (`missed_at`). `confirm_habit_timer` is the answer.
The timer is not `start_tracker` / `stop_tracker`, which pause the
habit itself. The rank system itself can only be changed in the web UI.

## Destructive operations

Permanent deletion/removal tools exist but are disabled by default.

To enable them:

```env
ANYHABIT_MCP_ALLOW_DESTRUCTIVE=true
```

This gates:

- permanent tracker deletion
- log deletion
- journal deletion
- removing a group member
- deleting/disbanding a group

Archiving a tracker is not considered destructive because its history remains.

## Intentionally not exposed

The MCP server does not expose:

- deleting the AnyHabit account
- password changes
- creating/revoking API tokens
- destructive backup replacement/import
- webhook secret management

Those are security/administrative surfaces rather than normal habit-assistant
actions.

## Files

```text
mcp/
├── server.py
├── anyhabit_client.py
├── config.py
├── pyproject.toml
├── Dockerfile
├── .dockerignore
├── mcp.json.example
├── docker-compose.mcp.example.yml
├── README.md
└── tests/
    └── test_config.py
```
