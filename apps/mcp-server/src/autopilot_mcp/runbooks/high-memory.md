# Memory nearly full

**Check first**

1. `get_computer`: how much memory is installed, and how long has the computer been on?
2. `get_metrics` for `24h` and `7d`: steady growth since the last start suggests a leak.
3. `compare_with_lab`: if every computer is full, the lab's software needs more memory.

**Likely causes**

- Many open programs, or a program that never releases memory.
- Too little memory installed for the software in use.

**What may help**

- Closing unused programs. A person at the computer must do this.
- `restart_computer`, when a long uptime and steady growth support it. High risk.
- Buying memory, when the whole lab shows the same pattern.
