"""An in-memory stand-in for the OS keyring, so no test touches the real one. The module name is spoofed so
wallet.keystore accepts it like Secret Service."""


class FakeKeyring:
    __module__ = "keyring.backends.SecretService"

    def __init__(self):
        self.d = {}
        self.fail = None   # set to an exception to simulate a locked or missing keyring

    def _chk(self):
        if self.fail is not None:
            raise self.fail

    def get_password(self, s, a):
        self._chk()
        return self.d.get((s, a))

    def set_password(self, s, a, v):
        self._chk()
        self.d[(s, a)] = v

    def delete_password(self, s, a):
        self._chk()
        self.d.pop((s, a), None)
