# A system service is not running

**Check first**

1. `list_system_processes`: which entry is `stopped`? `disabled` and `not_installed` are choices,
   not faults.
2. `get_diagnostic_report`: how long has it been stopped?
3. `list_action_history`: was it restarted recently? A service that stops again needs a person.

**What may help**

- Print service: `restart_service` with `print_spooler`. Print jobs in progress may be lost.
- Time service: `restart_service` with `time_service`, or `sync_time` if only the clock is wrong.
- Antivirus engine: no action exists on purpose. A person must check whether another product is
  installed, and turn protection back on.
