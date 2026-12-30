# Explain and enforce the macOS Force Stop safety boundary

The current macOS backend can verify an executable, boot arguments and process start time. None binds a later kill(pid) to that process. A process can exit and the PID can be reused after the last check. A kqueue exit notification cannot make signaling atomic. Leave Force Stop disabled until a stable identity-bound termination mechanism and lock verification are available. Check the disabled action and tooltip before and after restarting Manager. On Linux keep the explicit confirmation and cancel it to verify no signal is sent.
