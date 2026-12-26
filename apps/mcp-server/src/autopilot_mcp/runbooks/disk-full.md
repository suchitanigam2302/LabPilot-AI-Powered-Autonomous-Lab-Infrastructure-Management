# Drive nearly full

**Check first**

1. `get_computer`: which drive is full? `system` holds the operating system.
2. `get_metrics` for `7d`: is it filling quickly or slowly?
3. `compare_with_lab`: a shared pattern suggests large course files or updates.
4. `list_action_history`: were temporary files deleted recently, and how much did that free?

**Likely causes**

- Old temporary files and update leftovers.
- Large course files or old user profiles. The platform cannot see files, so say so.

**What may help**

- `clear_temp_files` with `min_age_days` of 30 or more. It only touches the system's shared
  temporary folders, and cannot be undone. Do not suggest it again if it freed little last time.
- A person moving course files to shared storage, or removing old profiles under college policy.
