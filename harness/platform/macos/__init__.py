# harness/platform/macos/__init__.py
# Purpose: macOS's own code: the Seatbelt sandbox (macos_seatbelt, macos_sandbox) and the Mac's
#   jails, processes, network and sockets (macos_jail, macos_process, macos_net, macos_sockets),
#   and the tool probe a Mac jail runs (macos_tool_probe).
# Used by: harness.runtime.jail and confine (on macOS), the broker, the Mac app's runtime
#   (desktop/macos/runtime).
