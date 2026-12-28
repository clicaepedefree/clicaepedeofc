"""One public observation over a dedicated authenticated SSH stdio channel.

The workstation keeps the API key out of this protocol. Only LiveProofs can
combine the response with native routing, direct DB and container evidence.
Use unbuffered file descriptors, never a stream shared with logs.
"""
import json
import os
import re
import secrets
import select
import time

import panel_client as panel


class Rejected(RuntimeError):
    pass


def require(ok):
    if not ok:
        raise Rejected('public-exchange-unproven')


def unique(pairs):
    row = dict(pairs)
    require(len(row) == len(pairs))
    return row


class PublicExchange:
    def __init__(self, read_fd, write_fd, *, deadline):
        self.reader, self.writer = read_fd, write_fd
        self.deadline = deadline
        self.used = False

    def _roundtrip(self, challenge, end):
        request = json.dumps(challenge, separators=(',', ':')).encode('ascii') + b'\n'
        require(select.select([], [self.writer], [], max(0, end-time.monotonic()))[1])
        require(os.write(self.writer, request) == len(request))
        buf = bytearray()
        while len(buf) < 4096:
            require(select.select([self.reader], [], [], max(0, end-time.monotonic()))[0])
            block = os.read(self.reader, 4096-len(buf))
            require(block)
            buf.extend(block)
            if b'\n' in block:
                require(buf.endswith(b'\n') and buf.count(b'\n') == 1)
                return json.loads(buf.decode('ascii'), object_pairs_hook=unique)
        raise Rejected('public-reply-limit')

    def verify_public(self, host, domain_id, evolution_id, instance_ids_sha256):
        require(not self.used)
        self.used = True
        require(host == panel.HOSTNAME and type(domain_id) is str
                and re.fullmatch('[A-Za-z0-9_-]{1,128}', domain_id)
                and all(type(v) is str and re.fullmatch('[a-f0-9]{64}', v)
                        for v in (evolution_id, instance_ids_sha256)))
        sent_ns = time.time_ns()
        end = min(self.deadline, time.monotonic()+55)
        require(time.monotonic() < end)
        challenge = dict(nonce=secrets.token_hex(16), host=host, domain_id=domain_id,
                         evolution_id=evolution_id, expected_instance_ids_sha256=instance_ids_sha256)
        expected = dict(schema=1, nonce=challenge['nonce'], host=host, domain_id=domain_id,
                        evolution_id=evolution_id, instance_ids_sha256=instance_ids_sha256,
                        missing_status=401, invalid_status=401, valid_status=200, tls_valid=True,
                        backend_attributed=True, denied_count=4)
        try:
            reply = self._roundtrip(challenge, end)
            require(time.monotonic() < end and type(reply) is dict
                    and set(reply) == set(expected) | {'redirect_status', 'observed_at_local_ns'})
            require(all(type(reply[k]) is type(v) and reply[k] == v for k,v in expected.items()))
            require(type(reply['redirect_status']) is int and reply['redirect_status'] in (301, 308))
            stamp = reply.pop('observed_at_local_ns')
            require(type(stamp) is str and re.fullmatch('[0-9]{19}', stamp))
            # Only tolerate small clock skew; nonce and monotonic expiry still apply.
            skew = 5_000_000_000
            require(sent_ns - skew <= int(stamp) <= time.time_ns() + skew)
        except Exception:
            raise Rejected('public-exchange-unproven') from None
        del reply['nonce']
        reply['observed_at_ns'] = time.time_ns()
        return reply
