---
name: routines
description: How to create, change, pause and test recurring routines and follow-ups well
---
Routines are scheduled prompts that run later with NO conversation context, so write each one to stand alone.

- Create with `schedule_add` (`when`: "HH:MM daily|weekdays|weekends|mon,wed,fri" for a routine, or an ISO time with
  offset for one-off). Confirm in one line, e.g. "Done: weekdays 8:00."
- The prompt must say: what to check, which tools to use, what counts as worth texting, and to reply exactly
  `NO_REPLY` when there's nothing new. Quiet routines are good routines.
- To change one, use `schedule_update` (only the fields you pass change). To stop temporarily, `schedule_pause`;
  to restart, `schedule_resume`. To retire, `schedule_cancel`. Use `schedule_list` to find ids first.
- To test one, `schedule_run_now` fires it within about 15 seconds without changing its normal time.
- For a date you discovered (a deadline, a bill), schedule check-ins BEFORE it, not on it.
- If a routine relies on a skill, put "load the `<name>` skill first" in its prompt.
- Routines may only do what he asked for; never put secrets in a routine prompt.
