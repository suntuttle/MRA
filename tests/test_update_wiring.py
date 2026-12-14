import json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from morning.update_integration import relay,pipe_name

class UpdateWiringTests(unittest.TestCase):
    def test_managed_flag_cannot_bypass_missing_supervisor(self):
        with patch('sys.frozen',True,create=True),patch('morning.update_integration.installation',return_value=Path('Updater')),patch('morning.update_integration.supervisor_pid',return_value=None):
            with self.assertRaisesRegex(RuntimeError,'잠금'):
                relay(['--managed'])
            with self.assertRaisesRegex(RuntimeError,'잠금'):
                relay(['--worker','keep-sessions'])

    def test_supervised_worker_keeps_original_arguments(self):
        args=['--worker','run','--scheduled']
        with patch('sys.frozen',True,create=True),patch('morning.update_integration.installation',return_value=Path('Updater')),patch('morning.update_integration.supervisor_pid',return_value=123):
            self.assertIsNone(relay(args))
        self.assertEqual(args,['run','--scheduled'])

    def test_schedule_is_queued_while_manual_job_is_active(self):
        os.environ['QT_QPA_PLATFORM']='offscreen'
        from PySide6.QtWidgets import QApplication
        from morning.desktop import Dashboard
        from morning.runner import SEOUL
        from datetime import datetime
        app=QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory,patch.dict(os.environ,{'MORNING_ROUTINE_HOME':directory}):
            root=Path(directory);request=root/'scheduled-request.json'
            window=Dashboard()
            request.write_text(json.dumps({'date':datetime.now(SEOUL).date().isoformat(),'status':'pending'}))
            window.process=object()
            window.dispatch_scheduled()
            self.assertEqual(json.loads(request.read_text())['status'],'pending')
            window.process=None
            with patch.object(window,'run_today') as run:
                window.dispatch_scheduled()
                run.assert_called_once_with(scheduled=True)
            self.assertEqual(json.loads(request.read_text())['status'],'running')
            window.close();app.processEvents()

if __name__=='__main__':unittest.main()
