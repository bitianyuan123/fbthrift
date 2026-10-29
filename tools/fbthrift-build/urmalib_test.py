#!/usr/bin/env python3
import tempfile
from pathlib import Path
import unittest
from urmalib import identity

class ExternalSDKTest(unittest.TestCase):
    def fixture(self, root):
        for name in ('Core.h','NativeProvider.h','FollyTransport.h','PreparedReservoir.h','NativePreparedCore.h'):
            p=root/'include/urmalab'/name; p.parent.mkdir(parents=True,exist_ok=True);p.write_text('header')
        p=root/'lib/cmake/UrmaLab/UrmaLabConfig.cmake';p.parent.mkdir(parents=True);p.write_text('config')
        for component in ('core','native','folly'):
            (root/'lib'/('liburmalab_'+component+'_v3.a')).write_bytes(b'archive')
    def test_installed_identity_changes_with_linked_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);self.fixture(root)
            before=identity(prefix=root)
            (root/'lib/liburmalab_core_v3.a').write_bytes(b'updated')
            self.assertNotEqual(before['sha256'],identity(prefix=root)['sha256'])
            self.assertEqual(before['mode'],'installed')
    def test_missing_required_component_is_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);self.fixture(root)
            (root/'include/urmalab/FollyTransport.h').unlink()
            with self.assertRaisesRegex(RuntimeError,'FollyTransport'):identity(prefix=root)
    def test_requires_single_external_input(self):
        with self.assertRaises(RuntimeError):identity()
        with self.assertRaises(RuntimeError):identity(prefix='/one',source='/two')
    def test_application_wrapper_cannot_impersonate_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError,'independent'):identity(source=tmp)
if __name__=='__main__':unittest.main()
