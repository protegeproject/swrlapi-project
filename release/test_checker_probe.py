"""The strict-checker probe must resolve the prepared release parent."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

PATH = Path(__file__).resolve().parents[1] / 'ops/experiments/check-nullness-profile.py'
SPEC = importlib.util.spec_from_file_location('checker_probe', PATH)
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


class CheckerParentTest(unittest.TestCase):
    def test_release_parent_version_is_used_for_both_probe_compilations(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp) / 'pom.xml'
            parent.write_text('<project xmlns="http://maven.apache.org/POM/4.0.0"><version>9.8.7</version></project>')
            calls = []
            def compile_probe(command, **kwargs):
                calls.append(command)
                pom = Path(command[command.index('-f') + 1])
                version = ET.parse(pom).getroot().findtext('{http://maven.apache.org/POM/4.0.0}parent/{http://maven.apache.org/POM/4.0.0}version')
                self.assertEqual(version, '9.8.7')
                self.assertIn('-Pnullness', command)
                if len(calls) == 1:
                    return subprocess.CompletedProcess(command, 0, stdout='BUILD SUCCESS')
                return subprocess.CompletedProcess(command, 1, stdout='NullnessProbe.java:[4,12] [dereference.of.nullable] value')
            with patch('sys.argv', ['check-nullness-profile.py', '--parent', str(parent)]), \
                 patch.object(probe.subprocess, 'run', side_effect=compile_probe):
                probe.main()
            self.assertEqual(len(calls), 2)

    def test_missing_parent_version_stops_before_compiling(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp) / 'pom.xml'
            parent.write_text('<project/>')
            with patch('sys.argv', ['check-nullness-profile.py', '--parent', str(parent)]), \
                 patch.object(probe.subprocess, 'run') as compiler:
                with self.assertRaisesRegex(ValueError, 'declare its version'):
                    probe.main()
                compiler.assert_not_called()


if __name__ == '__main__':
    unittest.main()
