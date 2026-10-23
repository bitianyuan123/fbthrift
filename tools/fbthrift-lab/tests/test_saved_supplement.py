import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import saved_supplement as saved


class SupplementTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);self.folder=self.root/'saved'/'0000'
        self.folder.mkdir(parents=True);(self.folder/'run.json').write_text('{}')
        self.index={'schema_version':1,'plans':[{'selected':True,'suite':'pool','result_relative':'saved'}]}
        self.save_index()

    def save_index(self):
        (self.root/'workflow-index.json').write_text(json.dumps(self.index))

    def test_pool_projection_preserves_all_counters_and_marks_omissions(self):
        row={'run_id':'0000','parameters':{},'execution_status':'completed','valid_for_comparison':True,
             'parse_errors':[],'connections':{'status':'observed'},'source_directory':str(self.folder),
             'process_scope':'pair','process_memory':{'status':'observed'},
             'process_pools':{'pools':[{'fields':{'registrations':{'first':2,'last':2,'delta':0}},
              'raw_snapshots':[1]*30,'round_deltas':[{'round_index':i} for i in range(20)]}]}}
        stream=io.StringIO()
        with patch.object(saved,'analyze_run',return_value=row),contextlib.redirect_stdout(stream):
            self.assertEqual(saved.print_pools(self.root),0)
        rows=[json.loads(line) for line in stream.getvalue().splitlines()]
        pool=rows[1]['pools'][0]
        self.assertEqual(pool['fields']['registrations']['delta'],0)
        self.assertEqual(pool['raw_snapshots_omitted'],30)
        self.assertEqual(pool['round_deltas_omitted'],16)
        self.assertEqual([r['round_index'] for r in pool['round_deltas']],[0,17,18,19])

    def test_irq_reader_preserves_partial_reason_and_does_not_rewrite(self):
        self.index['plans'][0]['suite']='diagnostic-control';self.save_index()
        rows=[{'role':r,'host':{'files':{'/proc/interrupts':{'status':'partial',
               'representation':'interrupts_sparse_v1','reason':'malformed_per_cpu_counts',
               'rows':[{}]*4,'cpu_columns':['CPU0','CPU1']}}}} for r in ('server','client')]
        path=self.folder/'proc.jsonl';path.write_text(''.join(json.dumps(r)+'\n' for r in rows))
        before=path.read_bytes();stream=io.StringIO()
        with contextlib.redirect_stdout(stream):self.assertEqual(saved.print_irq_reason(self.root),0)
        values=[json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual(values[0]['reason'],'malformed_per_cpu_counts')
        self.assertEqual(values[0]['stored_irq_rows'],4)
        self.assertEqual(path.read_bytes(),before)

    def test_escape_and_active_capture_refused(self):
        self.index['plans'][0]['result_relative']='../escape';self.save_index()
        with self.assertRaisesRegex(ValueError,'escaped'):saved.directories(self.root,'pool')
        with patch.object(saved,'active_runners',return_value=[1]),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(saved.main([str(self.root)]),2)

    def test_one_bad_pool_does_not_hide_later_saved_runs(self):
        second=self.root/'saved/0001';second.mkdir();(second/'run.json').write_text('{}')
        output=io.StringIO()
        with patch.object(saved,'print_pool_run',side_effect=[ValueError('bad run'),True]) as action,contextlib.redirect_stdout(output):
            self.assertEqual(saved.print_pools(self.root),2)
        self.assertEqual(action.call_count,2)
        end=json.loads(output.getvalue().splitlines()[-1])
        self.assertEqual(end['runs'],2);self.assertEqual(end['invalid_runs'],1)

    def test_irq_error_text_and_outside_subfile(self):
        self.index['plans'][0]['suite']='diagnostic-control';self.save_index()
        rows=[{'role':r,'host':{'files':{'/proc/interrupts':{'status':'error','error':'reader failed'}}}}
              for r in ('server','client')]
        file=self.folder/'proc.jsonl';file.write_text(''.join(json.dumps(r)+'\n' for r in rows))
        output=io.StringIO()
        with contextlib.redirect_stdout(output):self.assertEqual(saved.print_irq_reason(self.root),0)
        self.assertEqual(json.loads(output.getvalue().splitlines()[0])['error'],'reader failed')
        file.unlink();file.symlink_to(self.root.parent/'outside-proc')
        with self.assertRaisesRegex(ValueError,'escapes'):saved.print_irq_reason(self.root)


if __name__=='__main__':unittest.main()
