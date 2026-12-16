"""Strict parser boundaries shared by MCP transport and API Key management."""
import unittest
from ioscoverage.server.mcp.validation import MAX_JSON_DEPTH, strict_json


class StrictJSONTests(unittest.TestCase):
    def test_depth_boundaries_ignore_escaped_string_delimiters(self):
        """The explicit budget applies to containers, never punctuation inside text."""
        self.assertIsInstance(strict_json('['*MAX_JSON_DEPTH+'0'+']'*MAX_JSON_DEPTH),list)
        with self.assertRaises(ValueError):
            strict_json('['*(MAX_JSON_DEPTH+1)+'0'+']'*(MAX_JSON_DEPTH+1))
        text='{"value":"'+r'\"[{\\'+']'*1000+'"}'
        self.assertEqual(len(strict_json(text)['value']),1004)

    def test_unicode_pairs_are_valid_but_lone_surrogates_and_nonfinite_numbers_are_rejected(self):
        """Overflow exponents and escaped object keys receive the same strict checks."""
        self.assertEqual(strict_json(r'{"value":"\ud83d\ude80"}')['value'],'🚀')
        self.assertEqual(strict_json('{"value":1e308}')['value'],1e308)
        for raw in (r'{"value":"\ud800"}',r'{"\udfff":1}', '{"value":1e999}',
                    '{"value":-1e999}', '{"value":NaN}', '{"value":Infinity}', '{"a":1,"a":2}'):
            with self.subTest(raw=raw), self.assertRaises((ValueError,UnicodeError)):
                strict_json(raw)
