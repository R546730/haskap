# harness/platform/linux/__init__.py
# Purpose: Linux's own code: the network a jail with a transparent way out is given (netjail,
#   its resolver configuration) and that jail's relay (netjail_forward); and, as a Rust project
#   beside them, command-check, the exec check's supervisor.
# Used by: harness.runtime.jail, harness.entries.broker and remote, the stack holder, and Windows'
#   forwarder (which runs the relay's serving code).
