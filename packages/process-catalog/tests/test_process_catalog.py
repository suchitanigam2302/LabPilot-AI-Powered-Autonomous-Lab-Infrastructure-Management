from autopilot_process_catalog import CATALOG


def test_the_catalog_is_exactly_the_reviewed_list() -> None:
    """Changing this test means changing what is collected from students' computers.

    Do the privacy review in docs/PROCESS_CATALOG.md first.
    """
    assert {
        key: (entry.windows.service, sorted(entry.linux.names), entry.reports_usage)
        for key, entry in CATALOG.items()
    } == {
        "antimalware_engine": ("WinDefend", ["clamd"], True),
        "os_update": ("TrustedInstaller", ["packagekitd", "unattended-upgr"], False),
        "print_spooler": ("Spooler", ["cupsd"], False),
        "time_service": ("W32Time", ["chronyd", "ntpd", "systemd-timesyn"], False),
    }


def test_linux_names_fit_the_kernel_limit() -> None:
    assert all(len(name) <= 15 for entry in CATALOG.values() for name in entry.linux.names)
