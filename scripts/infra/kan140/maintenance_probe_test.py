import json
import contextlib
import io
import subprocess
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

import maintenance_fence as fence
import maintenance_probe as probe


class NativeProbeTests(unittest.TestCase):
    def setUp(self):
        self.request = fence.ProbeRequest('a' * 32, 'b' * 64, 'c' * 32)
        self.value = {'responses': [dict(entrypoint=e, status=418,
                       owner_header=self.request.owner, redirected=False)
                       for e in ('http', 'https')]}

    def runner(self, value=None):
        return Mock(return_value=subprocess.CompletedProcess([], 0,
            json.dumps(self.value if value is None else value).encode(), b''))

    def test_real_boundary_is_fixed_get_child_with_hard_deadline(self):
        runner = self.runner()
        result = probe.NativeProbe(_run=runner)(self.request)
        self.assertEqual(result.request, self.request)
        self.assertEqual([r.status for r in result.responses], [418, 418])
        args, kwargs = runner.call_args
        self.assertEqual(args[0][1:3], ['-I', '-c'])
        self.assertEqual(args[0][3], probe.PROBE)
        self.assertEqual(kwargs['timeout'], 20)
        self.assertFalse(kwargs['check'])
        self.assertEqual(json.loads(kwargs['input']),
                         {'owner': 'a' * 32, 'challenge': 'c' * 32})
        self.assertIn('ssl.create_default_context()', probe.PROBE)
        self.assertNotIn('urlopen', probe.PROBE)

    def test_arbitrary_endpoint_and_untrusted_nonce_never_spawn(self):
        runner = self.runner()
        for request in (replace(self.request, host='localhost'),
                        replace(self.request, path='/send'),
                        replace(self.request, challenge='bad'),
                        replace(self.request, owner='private'),
                        replace(self.request, guard_sha256=True)):
            with self.subTest(request=request), self.assertRaises(fence.Rejected):
                probe.NativeProbe(_run=runner)(request)
        runner.assert_not_called()

    def test_wrong_origin_bare_denial_redirect_duplicate_or_extra_fail(self):
        cases = []
        for field, value in (('entrypoint', 'other'), ('status', True),
                             ('status', 200), ('owner_header', 'd' * 32),
                             ('redirected', True)):
            row = dict(self.value['responses'][0]); row[field] = value
            cases.append({'responses': [row, self.value['responses'][1]]})
        cases.extend([{}, {'responses': []}, {'responses': self.value['responses'] * 2},
                      {**self.value, 'private': 'sentinel'}])
        for value in cases:
            with self.subTest(value=value), self.assertRaises(fence.Rejected):
                probe.NativeProbe(_run=self.runner(value))(self.request)

    def test_timeout_and_remote_error_text_never_escape(self):
        for error in (OSError('PRIVATE_SENTINEL'),
                      subprocess.TimeoutExpired('fixture', 20)):
            with self.subTest(error=error), self.assertRaisesRegex(
                    fence.Rejected, '^native-denial-unproven$'):
                probe.NativeProbe(_run=Mock(side_effect=error))(self.request)
        for result in (subprocess.CompletedProcess([], 1, b'PRIVATE_SENTINEL', b'secret'),
                       subprocess.CompletedProcess([], 0, b'x' * 4097, b''),
                       subprocess.CompletedProcess([], 0, b'{"responses":[],"responses":[]}', b'')):
            with self.assertRaisesRegex(fence.Rejected, '^native-denial-unproven$'):
                probe.NativeProbe(_run=Mock(return_value=result))(self.request)


class ChildProbeTests(unittest.TestCase):
    def execute(self, *, owners=None, ages=None, status=418, location=None):
        response = Mock()
        response.status = status
        response.getheaders.return_value = (
            [('X-KAN140-Maintenance-Owner', 'a' * 32)] if owners is None else owners
        ) + ([] if ages is None else ages)
        response.getheader.return_value = location
        connection = Mock()
        connection.getresponse.return_value = response
        with patch('http.client.HTTPConnection', return_value=connection) as http, \
                patch('http.client.HTTPSConnection', return_value=connection) as https, \
                patch('sys.stdin', io.StringIO(json.dumps({'owner': 'a' * 32, 'challenge': 'c' * 32}))), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            exec(compile(probe.PROBE, '<fixed-probe-child>', 'exec'), {})
        return json.loads(output.getvalue()), http, https, connection

    def test_fixed_child_checks_both_protocols_and_fresh_query(self):
        value, http, https, connection = self.execute()
        self.assertEqual(len(value['responses']), 2)
        self.assertEqual(http.call_args.args, (fence.HOST,))
        self.assertEqual(https.call_args.args, (fence.HOST,))
        context = https.call_args.kwargs['context']
        self.assertTrue(context.check_hostname)
        self.assertEqual(connection.request.call_count, 2)
        for call in connection.request.call_args_list:
            self.assertEqual(call.args, ('GET', '/api?kan140_probe=' + 'c' * 32))
            self.assertEqual(call.kwargs['headers']['Cache-Control'], 'no-cache, no-store')
        connection.close.assert_called()

    def test_child_rejects_duplicate_owner_cached_response_or_redirect(self):
        cases = [dict(owners=[]),
                 dict(owners=[('X-KAN140-Maintenance-Owner', 'a' * 32)] * 2),
                 dict(owners=[('X-KAN140-Maintenance-Owner', 'b' * 32)]),
                 dict(ages=[('Age', '9')]), dict(status=302), dict(location='https://other')]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(AssertionError):
                self.execute(**case)


if __name__ == '__main__':
    unittest.main()
