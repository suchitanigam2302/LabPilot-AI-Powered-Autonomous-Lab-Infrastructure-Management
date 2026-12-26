# Processor busy for a long time

**Check first**

1. `get_computer`: is the reading fresh, and how long has the computer been on?
2. `get_metrics` for `1h` and `7d`: is this new, or does it happen every day?
3. `compare_with_lab`: if the whole lab is busy, look for something shared, such as an update.
4. `list_system_processes`: is an update or antivirus process using the processor?

**Likely causes**

- A system update or antivirus scan. This ends on its own; wait up to an hour.
- A computer that has not been restarted for weeks.
- A program used in class. The platform cannot see programs, so say so.

**What may help**

- No action, if an update or scan explains it.
- `restart_computer`, only when nobody is using it. It is high risk and needs an administrator.

**Do not** recommend turning off antivirus protection.
