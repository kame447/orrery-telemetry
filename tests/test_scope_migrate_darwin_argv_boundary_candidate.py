import ctypes
import struct
from types import SimpleNamespace

import pytest
from bin.lib import scope_migrate_checks as checks


@pytest.mark.parametrize("raw, expected", [
    (struct.pack("=i", 2) + b"/bin/sh\0\0/bin/sh\0/tmp/run-agentstack-mail.sh",
     None),
    (struct.pack("=i", 2) + b"/bin/sh\0\0/bin/sh\0/tmp/path with spaces/run-agentstack-mail.sh\0",
     ["/bin/sh", "/tmp/path with spaces/run-agentstack-mail.sh"]),
    (struct.pack("=i", 3) + b"/bin/sh\0\0/bin/sh\0\0arg\0ENV=x\0",
     ["/bin/sh", "", "arg"]),
    (struct.pack("=i", 1) + b"/bin/sh\0\0", None),
])
def test_darwin_argv_requires_every_argument_to_be_nul_terminated(monkeypatch, raw, expected):
    def sysctl(mib, count, buffer, size, new, new_size):
        size._obj.value = len(raw)
        if buffer is not None:
            ctypes.memmove(buffer, raw, len(raw))
        return 0

    monkeypatch.setattr(ctypes, "CDLL", lambda *args, **kwargs: SimpleNamespace(sysctl=sysctl))
    assert checks._darwin_arguments(61000) == expected
