"""Smart continuous goals: observe -> decide -> act -> wait for change, until the user says stop.

Pure Python with injected pieces (observer, actor, deciders, clock), so it is tested with fakes and the daemon
only wires the real screen, bridge and models in. See manager.GoalManager for the entry point."""
