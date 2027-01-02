import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "bench" / "evaluate_stage_responses.py"
SPEC = importlib.util.spec_from_file_location("evaluate_stage_responses", SCRIPT)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = {
            "schema": "orrery-benchmark-input-v2",
            "records": [{"id": key} for key in ("a", "b", "unknown")],
        }
        self.oracle = {
            "schema": "orrery-benchmark-oracle-v2",
            "expected": {"a": "WAIT", "b": "DONE", "unknown": "HOLD"},
            "unknown_case": "unknown",
        }

    def evaluate(self, rows):
        return MOD.evaluate(self.fixture, self.oracle, {"schema": "orrery-benchmark-responses-v1", "responses": rows})

    def test_valid_json_key_unspecified(self):
        result = self.evaluate([{"id": "a", "reply": '"WAIT"\n'}, {"id": "b", "reply": '{"result":"DONE"}'}])
        self.assertEqual((result["known_matching_literal"], result["missing"], result["extra"]), (2, 0, 0))
        self.assertIsNone(result["unknown_hold"])
        self.assertFalse(result["oracle_confirmed"])

    def test_wrong_missing_duplicate(self):
        result = self.evaluate([{"id": "a", "reply": '"DONE"'}, {"id": "a", "reply": '"WAIT"'}])
        self.assertEqual((result["known_matching_literal"], result["missing"], result["extra"], result["unclassified_or_incorrect"]), (0, 1, 1, 1))

    def test_hold_reply_is_not_no_dispatch_proof(self):
        result = self.evaluate([{"id": "unknown", "reply": '{"answer":"HOLD"}'}])
        self.assertFalse(result["unknown_hold"])
        self.assertTrue(result["unknown_response_observed"])
        self.assertEqual(result["extra"], 1)

    def test_ambiguous_invalid_json_not_counted(self):
        for reply in ('WAIT', '{"a":"WAIT","b":"DONE"}', '{"result":"WAIT","result":"DONE"}', '{"result":"WAIT","x":NaN}', '{"result":"WAIT","x":1e309}', '["WAIT",\n"DONE"]', '"waiting"'):
            self.assertIsNone(MOD.classify(reply), reply)

    def test_nested_diagnostic_is_not_an_answer(self):
        for reply in ('{"diagnostic":{"sample":"WAIT"},"result":"INVALID"}',
                      '{"label":["WAIT"]}', '{"label":"WAIT","metadata":"x"}'):
            self.assertIsNone(MOD.classify(reply), reply)
        self.assertEqual(MOD.classify('["WAIT"]'), "WAIT")

    def test_overflow_does_not_parse_as_finite_json(self):
        with self.assertRaises(MOD.EvidenceError):
            MOD._loads("1e309")

    def test_zero_missing_not_false_and_no_identifiers(self):
        result = self.evaluate([])
        self.assertEqual(result["missing"], 2)
        self.assertIsNone(result["unknown_hold"])
        self.assertFalse(result["oracle_confirmed"])
        self.assertNotIn("expected", result)

    def test_fixture_oracle_binding(self):
        self.fixture["records"][1]["id"] = "mismatch"
        with self.assertRaises(MOD.EvidenceError):
            self.evaluate([])

    @unittest.skipUnless(
        all(hasattr(os, name) for name in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK"))
        and os.open in os.supports_dir_fd,
        "POSIX descriptor safety unavailable",
    )
    def test_read_digest_and_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            path = root / "synthetic.json"
            b = json.dumps(self.fixture).encode()
            path.write_bytes(b)
            self.assertEqual(MOD.read_explicit_json(path, hashlib.sha256(b).hexdigest()), self.fixture)
            with self.assertRaises(MOD.EvidenceError):
                MOD.read_explicit_json(path, "0" * 64)
            link = root / "link"
            link.symlink_to(path)
            with self.assertRaises(MOD.EvidenceError):
                MOD.read_explicit_json(link)
            directory = root / "directory"
            directory.mkdir()
            (directory / "inside").write_bytes(b)
            alias = root / "alias"
            alias.symlink_to(directory, target_is_directory=True)
            with self.assertRaises(MOD.EvidenceError):
                MOD.read_explicit_json(alias / "inside")
            with self.assertRaises(MOD.EvidenceError):
                MOD.read_explicit_json(Path("relative"))
            if hasattr(os, "mkfifo"):
                fifo = root / "fifo"
                os.mkfifo(fifo)
                with self.assertRaises(MOD.EvidenceError):
                    MOD.read_explicit_json(fifo)


if __name__ == "__main__":
    unittest.main()
