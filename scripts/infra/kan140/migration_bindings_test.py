import hashlib
import json
import unittest
from unittest.mock import Mock, patch

import migration_bindings as b


class BindingTests(unittest.TestCase):
    def setUp(self):
        guards = b.proxy.panel_access.access_guards('192.0.2.5', 'example.easypanel.host')
        self.args = dict(api=Mock(), engine=Mock(), backup=Mock(), runtime=Mock(), docker=Mock(),
            fixture=Mock(), stage=Mock(), transfer=Mock(), gates=Mock(), fence=Mock(return_value=True),
            domain_id='qa-id', owner='a'*32, admin_address='192.0.2.5',
            default_hostname='example.easypanel.host',
            guard_pin=hashlib.sha256(json.dumps(guards).encode()).hexdigest(),
            pristine_files=[{'name':'fixture'}], read_fd=0, write_fd=1, deadline=99)
        for target in ('proxy.ProxyFiles', 'native_routing.Files'):
            mock = patch('migration_bindings.'+target)
            mock.start().return_value.read_record.return_value = None
            self.addCleanup(mock.stop)

    def test_binding_without_mutation(self):
        operator = b.bind(**self.args)
        operator._ready()
        self.args['api'].call.assert_not_called()
        self.args['docker'].run.assert_not_called()
        self.assertEqual(operator.routing.proxy_cleanup.keywords, {'maintenance_owner':'a'*32})
        self.assertIs(operator.coordinator.quiet_check.func, b.operational_completion.verify_silence)
        self.assertIs(operator.native_preproof.__self__.c, operator.coordinator)
        self.assertIsInstance(operator.native_preproof.__self__.public, b.public_exchange.PublicExchange)
        with patch.object(b.proxy.ExternalCheck, 'verify_loaded_native', return_value=True) as loaded, \
                patch.object(b.operational_proofs.LiveProofs, 'public_postproof', return_value=True):
            self.assertIs(operator.public_postproof(), True)
            self.assertEqual(loaded.call_count, 2)
            loaded.assert_called_with('qa-id', 'a'*32)

    def test_reject_before_api(self):
        for bad in ({'owner':'wrong'}, {'admin_address':'192.0.2.6'}, {'fence':lambda:False}):
            with self.assertRaises(b.m.Rejected):
                b.bind(**{**self.args, **bad})
        self.args['api'].call.assert_not_called()
