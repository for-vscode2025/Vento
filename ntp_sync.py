"""NTP atomic clock offset synchronization for Pyrogram MTProto clients.

Computes the exact offset between local OS clock and atomic UTC (via stdlib
UDP NTP query, zero extra dependencies) and monkey-patches Pyrogram's
MsgId timestamp source so every MTProto packet uses synchronized time.
This prevents `BadMsgNotification: client time has to be synchronized`
regardless of local OS clock drift, without requiring root/admin privileges.
"""

import logging
import socket
import struct
import time as _time

logger = logging.getLogger(__name__)

NTP_SERVERS = ("time.google.com", "time.cloudflare.com", "pool.ntp.org")
NTP_PORT = 123
NTP_TIMEOUT = 2.0
# Seconds between 1900-01-01 (NTP epoch) and 1970-01-01 (Unix epoch)
_NTP_UNIX_EPOCH_DELTA = 2208988800


def _ntp_query(server, timeout=NTP_TIMEOUT):
    """Query a single NTP server, return server unix time (float)."""
    pkt = b"\x1b" + 47 * b"\x00"
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(pkt, (server, NTP_PORT))
        data, _ = sock.recvfrom(512)
    finally:
        sock.close()
    if len(data) < 48:
        raise ValueError(f"short NTP response from {server}")
    _t = struct.unpack("!12I", data)
    secs, frac = _t[10], _t[11]
    return secs - _NTP_UNIX_EPOCH_DELTA + frac / float(1 << 32)


def get_ntp_offset(timeout=NTP_TIMEOUT):
    """Return NTP_OFFSET = server_unix_time - local_time (best RTT server).
    Returns 0.0 if all servers fail."""
    best = None
    for server in NTP_SERVERS:
        try:
            t0 = _time.time()
            server_time = _ntp_query(server, timeout)
            t1 = _time.time()
            rtt = t1 - t0
            # offset relative to the midpoint of the round trip
            offset = server_time - (t0 + t1) / 2.0
            if best is None or rtt < best[1]:
                best = (offset, rtt, server)
        except Exception as e:
            logger.info(f"NTP query to {server} failed: {type(e).__name__}: {e}")
            continue
    if best is None:
        logger.warning("All NTP servers unreachable, using offset 0.0")
        return 0.0
    offset, rtt, server = best
    logger.info(f"NTP sync via {server}: offset={offset:+.3f}s rtt={rtt * 1000:.0f}ms")
    return offset


class _TimeShim:
    """Drop-in replacement for the `time` module inside pyrogram's msg_id
    module: time.time() returns local time + NTP offset."""

    def __init__(self, offset):
        self._offset = offset

    def time(self):
        return _time.time() + self._offset

    def __getattr__(self, name):
        return getattr(_time, name)


def apply_msg_id_offset(offset):
    """Monkey-patch pyrogram.session.internals.msg_id's time source so
    MsgId uses synchronized UTC. Returns True on success."""
    try:
        from pyrogram.session.internals import msg_id as _msg_id
        _msg_id.time = _TimeShim(offset)
        return True
    except Exception as e:
        logger.warning(f"Failed to patch pyrogram MsgId time source: {e}")
        return False


def sync_and_patch():
    """Full sync: compute NTP offset and patch MsgId. Returns (offset, patched)."""
    offset = get_ntp_offset()
    patched = apply_msg_id_offset(offset)
    return offset, patched
