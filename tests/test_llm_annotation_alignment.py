"""Offline regressions for open-judge score attribution (synthetic data only)."""

import copy
import random
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "llmeval"))
from utils import utils

# The real evaluator's imports normally load GPU dependencies. These tests
# exercise compute_scores, its actual prompt construction and score parser,
# with a deterministic stand-in for completions, not a model or GPU.
transformers = types.ModuleType("transformers")
transformers.AutoTokenizer = object
vllm = types.ModuleType("utils.vllm")
vllm.VLLM = object
with patch.dict(
    sys.modules,
    {"torch": types.ModuleType("torch"), "transformers": transformers, "utils.vllm": vllm},
):
    from open_llmeval import LLMEvaluator


def make_example(conversation_id, tutor_model=None):
    responses = {"Other": {"response": "Another synthetic response."}}
    if tutor_model:
        responses[tutor_model] = {"response": f"response-{conversation_id}"}
    return {
        "conversation_id": conversation_id,
        "conversation_history": "Student: Synthetic mathematics question.",
        "anno_llm_responses": responses,
    }


class FakeJudge:
    def completions(self, inputs, **kwargs):
        # Different valid ratings and one unparseable result make even
        # a one-record shift in the filtered batch observable.
        result = []
        for messages in inputs:
            prompt = messages[-1]["content"]
            if "response-a" in prompt:
                result.append("Feedback [RESULT] 3")
            elif "response-c" in prompt:
                result.append("Feedback [RESULT] 1")
            elif "response-d" in prompt:
                result.append("Unparseable output")
            else:
                raise AssertionError("Prompt for a missing tutor")
        return result


class AnnotationAlignmentTests(unittest.TestCase):
    def test_compute_scores_preserves_filtered_conversation_alignment(self):
        for tutor_model in ("CustomTutor", "Novice"):
            with self.subTest(tutor_model=tutor_model):
                evaluator = LLMEvaluator.__new__(LLMEvaluator)
                evaluator.data = [
                    make_example("a", tutor_model),
                    make_example("missing"),
                    make_example("c", tutor_model),
                    make_example("d", tutor_model),
                ]
                evaluator.evaluation_type = "absolute"
                evaluator.llm_model_name = "fake-judge"
                evaluator.llm_model = FakeJudge()
                evaluator.llm_model_parama = {"temperature": 0}
                evaluator.with_ref = False
                missing_before = copy.deepcopy(evaluator.data[1])

                scores, errors, raw, annotated = evaluator.compute_mistake_location(
                    [tutor_model]
                )
                self.assertEqual(raw[tutor_model], [3, 1, None])
                self.assertEqual(scores[tutor_model], 2.0)
                self.assertAlmostEqual(errors[tutor_model], 100 / 3)
                self.assertEqual(annotated[1], missing_before)
                key = "Mistake_Location/fake-judge"
                self.assertEqual(
                    [
                        annotated[i]["anno_llm_responses"][tutor_model]["llm_annotation"][key]
                        for i in (0, 2, 3)
                    ],
                    ["Yes", "No", None],
                )

    def test_annotations_use_conversation_ids_not_input_order(self):
        data = [make_example("a", "CustomTutor"), make_example("c", "CustomTutor")]
        utils.update_llm_annotation(
            data, "CustomTutor", ["No", "Yes"], ["c", "a"], "metric"
        )
        self.assertEqual(
            [e["anno_llm_responses"]["CustomTutor"]["llm_annotation"]["metric"] for e in data],
            ["Yes", "No"],
        )

    def test_synthetic_mixed_coverage_batch_preserves_all_scores(self):
        data = [
            make_example(f"c{i}", "CustomTutor" if i % 4 != 1 else None)
            for i in range(400)
        ]
        ids = [
            example["conversation_id"]
            for example in data
            if "CustomTutor" in example["anno_llm_responses"]
        ]
        rng = random.Random(42)
        scores = [rng.choice(["Yes", "No", "To some extent", None]) for _ in ids]
        expected = dict(zip(ids, scores))

        utils.update_llm_annotation(data, "CustomTutor", scores, ids, "metric")
        actual = {
            example["conversation_id"]: response["llm_annotation"]["metric"]
            for example in data
            if (response := example["anno_llm_responses"].get("CustomTutor"))
            and "llm_annotation" in response
        }
        self.assertEqual(actual, expected)
        self.assertEqual(
            sum("CustomTutor" in e["anno_llm_responses"] for e in data), 300
        )

    def test_invalid_alignment_raises_without_partial_mutation(self):
        for scores, ids in (
            (["Yes"], ["a", "c"]),       # length mismatch
            (["Yes", "No"], ["a", "missing"]),  # no such tutor response
            (["Yes", "No"], ["a", "unknown"]),
            (["Yes", "No"], ["a", "a"]),       # duplicate input ID
        ):
            with self.subTest(scores=scores, ids=ids):
                data = [
                    make_example("a", "CustomTutor"),
                    make_example("missing"),
                    make_example("c", "CustomTutor"),
                ]
                before = copy.deepcopy(data)
                with self.assertRaises(ValueError):
                    utils.update_llm_annotation(data, "CustomTutor", scores, ids, "metric")
                self.assertEqual(data, before)

    def test_duplicate_conversation_ids_are_not_silently_overwritten(self):
        data = [make_example("a", "CustomTutor"), make_example("a", "CustomTutor")]
        before = copy.deepcopy(data)
        with self.assertRaises(ValueError):
            utils.update_llm_annotation(data, "CustomTutor", ["Yes"], ["a"], "metric")
        self.assertEqual(data, before)


if __name__ == "__main__":
    unittest.main()
