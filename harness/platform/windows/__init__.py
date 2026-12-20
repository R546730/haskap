# harness/platform/windows/__init__.py
# Purpose: Windows' own code: the AppContainer sandbox and jails (windows_sandbox, windows_jail),
#   the launcher and its launches (windows_launcher, windows_launch), the way-out forwarder, the
#   exec check, processes, terminals, signatures, mail and ntdll calls, and what every Python and
#   Node program in a jail loads first (windows_python, windows_node_stdio.cjs).
# Used by: harness.runtime.jail (on Windows), the broker, the Windows app's runtime
#   (desktop/windows/runtime).
