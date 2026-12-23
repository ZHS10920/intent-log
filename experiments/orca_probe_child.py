"""012 T-04a inert terminal occupant. No shell, model, disk writes or IP."""
import json
import os
from pathlib import Path
import socket


def supervise(channel, hello):
    channel.settimeout(3)
    channel.sendall((json.dumps(hello)+'\n').encode())
    try:
        with channel.makefile('rb') as incoming:
            if incoming.readline(64) != b'grant\n':
                return
            channel.sendall(b'ack\n')
            while incoming.readline(64) == b'lease\n':
                pass
    except (OSError, socket.timeout):
        return


if __name__ == '__main__':
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as control:
        control.settimeout(3)
        control.connect(str(Path(__file__).with_name('probe.sock')))
        supervise(control, dict(v=1, pid=os.getpid(), cwd=os.getcwd(),
                                handle=os.getenv('ORCA_TERMINAL_HANDLE',''),
                                token=os.getenv('INTENT_PROBE','')))
