"""CPU checks with synthetic data only. No GPU packages or model files required."""
import json
import unittest
from types import SimpleNamespace

from e2 import plan_document, prepare, requests
from e2.example import EXAMPLE, example
from e2.generation import REPETITION, decode, next_mode
from e2.questions import interleave, terms
from prompts.e2.render import merge_top100, search_terms


def finding(source, concept, search, **overrides):
    row = dict(sources=[source], concept=concept, search=search,
               kind="condition", assertion="present", state="ongoing")
    row.update(overrides)
    return row


class Questions(unittest.TestCase):
    def test_expected_synthetic_document(self):
        self.assertEqual(example(), json.loads((EXAMPLE / "expected.json").read_text()))

    def test_chunk_order_and_numbering(self):
        note = "FH:\nSkip.\nPMH:\n" + "\n".join(f"- Item {i}" for i in range(81))
        note += "\nHPI:\nExample.\nPast Surgical History:\n- Last"
        self.assertEqual(prepare(note)["s_0001"]["section_metadata"], "FH")
        jobs = list(requests(note))
        self.assertEqual([g for g, _, _ in jobs], ["history", "history", "hpi"])
        ids = [list(json.loads(m[1]["content"])["entries"]) for _, m, _ in jobs]
        self.assertEqual(len(ids[0]), 80)
        self.assertEqual(ids[1], ["s_0082", "s_0084"])
        self.assertEqual(ids[2], ["s_0083"])
        for keys, (_, _, schema) in zip(ids, jobs, strict=True):
            array = schema["properties"]["findings"]
            self.assertEqual(array["minItems"], 0)
            self.assertEqual(array["items"]["properties"]["sources"]["items"]["enum"], keys)

    def test_repair_or_discard_before_question_generation(self):
        note = "HPI:\nOne token. Asthma noted."
        rows = [finding("s_0001", "Asthma", "asthma"),
                finding("s_0002", "unmentioned", "unmentioned")]
        panels, meta, _ = plan_document(note, rows)
        self.assertEqual(panels["Q1"]["verbatim"], ["Asthma noted."])
        self.assertEqual(meta["failed_evidence"], [1])
        self.assertEqual(meta["counts"]["repaired"], 1)

    def test_pmh_exclusions_do_not_reenter(self):
        note = "PMH:\n- HTN\n- Asthma\n- Migraine\n- None"
        rows = [finding("s_0002", "Asthma", "asthma", assertion="absent"),
                finding("s_0003", "Migraine", "migraine", assertion="not_patient")]
        panels, meta, _ = plan_document(note, rows)
        self.assertEqual([v["search"] for v in panels.values()], ["hypertension"])
        self.assertTrue(meta["queries"]["Q1"]["auto"])
        self.assertFalse(plan_document(note, [], length_failed=True)[0])

    def test_dedup_keeps_first_search_and_three_distinct_sources(self):
        note = "HPI:\nAsthma. Asthma. Asthma. Asthma."
        rows = [finding(f"s_{i:04d}", "Asthma", "asthma" if i == 1 else "Asthma.")
                for i in range(1, 5)]
        panels, meta, keys = plan_document(note, rows)
        self.assertEqual(keys, {"asthma": "r1"})
        self.assertEqual(len(panels), 1)
        self.assertEqual(meta["queries"]["Q1"]["sources"], ["s_0001", "s_0002", "s_0003"])
        self.assertEqual(meta["counts"]["extra_sources_beyond_three"], 1)

    def test_resolved_search_and_rank_fusion_match_original(self):
        term = "personal history of eczema"
        self.assertEqual(terms(term, "resolved"), [term, "eczema"])
        for state in ("ongoing", "resolved", None):
            self.assertEqual(terms(term, state), search_terms(term, state))
        rankings = [[str(i) for i in range(100)], [str(i) for i in range(50, 150)]]
        self.assertEqual(interleave(rankings, 100), merge_top100(rankings))
        self.assertEqual(interleave(rankings, 10), merge_top100(rankings)[:10])


class Recovery(unittest.TestCase):
    def test_repetition_takes_precedence_over_valid_partial_json(self):
        self.assertEqual(REPETITION, dict(min_pattern_size=32, max_pattern_size=2048, min_count=3))
        reply = SimpleNamespace(token_ids=list(range(32)) * 3,
                                finish_reason="stop", stop_reason="repetition_detected")
        tokenizer = SimpleNamespace(convert_tokens_to_ids=lambda _: 999,
                                    decode=lambda *a, **kw: '{"findings":[]}')
        event = decode(reply, tokenizer)
        self.assertEqual(event["status"], "repetition")
        self.assertEqual(event["repeat_audit"]["period"], 32)
        self.assertIsNone(event["parsed"])

    def test_greedy_then_one_recovery_sample(self):
        attempts = []
        for mode in ["greedy", "greedy", "sample"]:
            self.assertEqual(next_mode(attempts), mode)
            attempts.append(dict(status="repetition", decoding=mode))
        self.assertIsNone(next_mode(attempts))

    def test_parse_and_schema_failure_signatures(self):
        for status in ("schema", "parse_error"):
            a = dict(decoding="greedy", status=status, output_hash="a", cached_tokens=0)
            b = dict(a, cached_tokens=16)
            self.assertEqual(next_mode([a]), "greedy")
            self.assertEqual(next_mode([a, b]), "greedy")
            self.assertIsNone(next_mode([a, b, a]))

    def test_no_retries_after_success_or_context_limit(self):
        for s in ("ok", "length", "context"):
            self.assertIsNone(next_mode([dict(decoding="greedy", status=s)]))


if __name__ == "__main__":
    unittest.main()
