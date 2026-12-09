"""Keep launcher failures diagnosable without accepting missing graphical results."""
import contextlib
import io
from pathlib import Path
import re
import runpy
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).resolve().parents[1] / 'ops/experiments/run-graphical-smoke.py'


class GraphicalRunnerTest(unittest.TestCase):
    def run_fixture(self, result=None, exit_code=None, platform='linux'):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            host = root / 'host'
            (host / 'conf').mkdir(parents=True)
            plugin, fixture, ontology = (root / name for name in ('plugin.jar', 'fixture.jar', 'smoke.ttl'))
            for path in (plugin, fixture, ontology):
                path.write_bytes(b'fixture input')
            evidence = root / 'retained-evidence'
            process = Mock(pid=123, returncode=exit_code)
            process.poll.return_value = exit_code

            def launch(*args, **kwargs):
                kwargs['stdout'].write('synthetic launcher diagnostic\n')
                config = (Path(kwargs['cwd']) / 'conf/jvm.conf').read_text()
                if result is not None:
                    output = re.search(r'-Dswrlapi.guiSmoke=([^ ]+)', config)[1]
                    Path(output).write_text(result)
                return process

            output = io.StringIO()
            error = None
            argv = [str(SCRIPT), str(host), str(plugin), str(fixture), str(ontology),
                    '--java-home', str(root / 'jdk'), '--evidence-dir', str(evidence)]
            with patch.object(sys, 'argv', argv), patch('subprocess.Popen', side_effect=launch), \
                    patch('subprocess.run') as setup, patch('sys.platform', platform), \
                    patch('os.killpg'), patch('time.sleep'), \
                    patch('time.monotonic', side_effect=[0, 0, 121]), \
                    contextlib.redirect_stdout(output):
                try:
                    runpy.run_path(str(SCRIPT), run_name='__main__')
                except SystemExit as failure:
                    error = str(failure)
            if platform == 'linux':
                setup.assert_called_once()
                command = setup.call_args.args[0]
                self.assertIn('-Djava.util.prefs.PreferencesFactory=java.util.prefs.FileSystemPreferencesFactory', command)
                self.assertTrue(any(value.startswith('-Djava.util.prefs.userRoot=') for value in command))
                self.assertTrue(setup.call_args.kwargs['check'])
            else:
                setup.assert_not_called()
            retained = {path.name: path.read_text() for path in evidence.iterdir()}
            return error, output.getvalue(), retained

    def test_early_launcher_exit_retains_and_prints_its_diagnostic(self):
        error, output, retained = self.run_fixture(exit_code=7)
        self.assertIn('exit 7', error)
        self.assertIn('synthetic launcher diagnostic', output)
        self.assertEqual(retained, {'launch.log': 'synthetic launcher diagnostic\n'})

    def test_timeout_without_a_result_remains_a_failure(self):
        error, output, retained = self.run_fixture()
        self.assertIn('No graphical PASS', error)
        self.assertIn('synthetic launcher diagnostic', output)
        self.assertNotIn('result.txt', retained)

    def test_explicit_graphical_failure_is_retained_and_rejected(self):
        error, output, retained = self.run_fixture(result='FAIL: synthetic assertion\n')
        self.assertIn('Graphical regression failed', error)
        self.assertEqual(retained['result.txt'], 'FAIL: synthetic assertion\n')
        self.assertIn('synthetic launcher diagnostic', output)

    def test_only_an_explicit_pass_result_succeeds(self):
        error, output, retained = self.run_fixture(result='GRAPHICAL PLUGIN PASS\n')
        self.assertIsNone(error)
        self.assertEqual(retained['result.txt'], 'GRAPHICAL PLUGIN PASS\n')
        self.assertNotIn('launcher output (last', output)

    def test_macos_does_not_use_the_linux_native_preferences_factory(self):
        error, output, retained = self.run_fixture(result='GRAPHICAL PLUGIN PASS\n', platform='darwin')
        self.assertIsNone(error)
        self.assertEqual(retained['result.txt'], 'GRAPHICAL PLUGIN PASS\n')


if __name__ == '__main__':
    unittest.main()
