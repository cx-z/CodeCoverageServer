"""MCP preserves stable optional classification provenance without inventing it."""
import unittest
from ioscoverage.server.mcp.projections import line
from ioscoverage.server.mcp.output_contracts import LINE,evidence_schema
from ioscoverage.server.mcp.validation import validate


class MCPClassificationProofTests(unittest.TestCase):
    def test_file_component_and_project_proofs_survive_closed_output_validation(self):
        root={'$defs':{'evidence':evidence_schema()}}
        for proof in ('file_rule','component_model','project_declaration'):
            with self.subTest(proof=proof):
                row=line(dict(new_line_number=1,state='not_measurable',reason='host_tool',proof_kind=proof,
                    coverage_engine='jacoco',coverage_source='none',source_text='run();',regions=[]))
                self.assertEqual(row['proof_kind'],proof)
                validate(row,LINE,root)
        row=line(dict(new_line_number=1,state='unknown',coverage_source='none',regions=[]))
        self.assertNotIn('proof_kind',row)
        validate(row,LINE,root)
