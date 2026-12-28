import json
import os
import socket
import time
import unittest
from unittest.mock import patch

import public_exchange as p


class PublicExchangeTests(unittest.TestCase):
    args = (p.panel.HOSTNAME, 'qa-domain', 'b'*64, 'c'*64)

    def reply(self, request, end):
        return dict(schema=1, nonce=request['nonce'], host=self.args[0], domain_id=self.args[1],
                    evolution_id=self.args[2], instance_ids_sha256=self.args[3],
                    missing_status=401, invalid_status=401, valid_status=200, tls_valid=True,
                    backend_attributed=True, denied_count=4, redirect_status=308,
                    observed_at_local_ns=str(time.time_ns()))

    def test_binding(self):
        probe = p.PublicExchange(0, 1, deadline=time.monotonic()+60)
        with patch.object(probe, '_roundtrip', side_effect=self.reply) as transport:
            before = time.time_ns()
            row = probe.verify_public(*self.args)
            self.assertLessEqual(before, row['observed_at_ns'])
            self.assertNotIn('nonce', row)
            self.assertNotIn('observed_at_local_ns', row)
            self.assertEqual(set(transport.call_args.args[0]),
                             {'host','domain_id','evolution_id','expected_instance_ids_sha256','nonce'})
            with self.assertRaises(p.Rejected):
                probe.verify_public(*self.args)
            transport.assert_called_once()

    def test_rejects_mismatch_and_extra_fields(self):
        for field, bad in dict(nonce='old', host='other', domain_id='foreign', schema=True,
                               evolution_id='d'*64, instance_ids_sha256='e'*64,
                               redirect_status=302, tls_valid=1, valid_status=401,
                               denied_count=3, observed_at_local_ns='invalid', extra='sensitive').items():
            probe = p.PublicExchange(0, 1, deadline=time.monotonic()+60)
            with self.subTest(field=field), patch.object(probe, '_roundtrip',
                    side_effect=lambda *a: {**self.reply(*a), field: bad}):
                with self.assertRaisesRegex(p.Rejected, '^public-exchange-unproven$'):
                    probe.verify_public(*self.args)

    def test_stale_or_future_timestamp(self):
        for offset in (-90, 90):
            probe = p.PublicExchange(0, 1, deadline=time.monotonic()+60)
            with patch.object(probe, '_roundtrip', side_effect=lambda *a: {
                    **self.reply(*a), 'observed_at_local_ns':str(time.time_ns()+offset*10**9)}):
                with self.assertRaises(p.Rejected):
                    probe.verify_public(*self.args)

    def test_late_response(self):
        probe = p.PublicExchange(0, 1, deadline=10)
        with patch.object(probe, '_roundtrip', side_effect=self.reply), \
                patch.object(p.time, 'monotonic', side_effect=[1, 2, 10]):
            with self.assertRaises(p.Rejected):
                probe.verify_public(*self.args)

    @unittest.skipIf(os.name == 'nt', 'VPS uses POSIX pipes')
    def test_framing(self):
        for malformed in (b'{}\n{}\n', b'a'*4096, b'{"a":1,"a":2}\n', b'{}', b''):
            with self.subTest(size=len(malformed)):
                left, right = socket.socketpair()
                with left, right:
                    right.sendall(malformed)
                    right.shutdown(socket.SHUT_WR)
                    probe = p.PublicExchange(left.fileno(), left.fileno(), deadline=time.monotonic()+1)
                    with self.assertRaises(p.Rejected):
                        probe.verify_public(*self.args)
                    self.assertEqual(json.loads(right.recv(4096))['host'], self.args[0])
