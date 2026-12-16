import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

import app as app_module
from app import app


class LLMObservabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)

    def test_rag_answer_reports_usage_and_trace(self) -> None:
        response = self.client.post(
            "/rag/ask",
            json={"question": "How are token costs measured?"},
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertGreater(body["usage"]["input_tokens"], 0)
        self.assertGreater(body["usage"]["output_tokens"], 0)
        self.assertGreater(body["usage"]["estimated_cost_usd"], 0)
        self.assertEqual(len(body["trace_id"]), 32)
        self.assertIn("guide-2", body["retrieved_documents"])

    def test_generation_failure_is_counted_and_returned_as_gateway_error(self) -> None:
        response = self.client.post(
            "/rag/ask",
            json={
                "question": "Explain token cost tracking",
                "simulate_error": True,
            },
        )

        self.assertEqual(response.status_code, 502)
        self.assertIn("Inspect the exported trace", response.json()["detail"])
        metrics = self.client.get("/metrics").text
        self.assertIn('rag_requests_total{status="error"}', metrics)

    def test_feedback_requires_score_in_range(self) -> None:
        accepted = self.client.post(
            "/feedback",
            json={"answer_id": "answer-test", "score": 5},
        )
        rejected = self.client.post(
            "/feedback",
            json={"answer_id": "answer-test", "score": 6},
        )

        self.assertEqual(accepted.status_code, 202)
        self.assertEqual(rejected.status_code, 422)
        metrics = self.client.get("/metrics").text
        self.assertIn("rag_answer_quality_score_count", metrics)

    def test_demo_cost_spike_reports_synthetic_high_usage(self) -> None:
        response = self.client.get("/demo/cost-spike")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["usage"]["input_tokens"], 100_000)

    def test_simulated_retrieval_delay_is_accepted(self) -> None:
        response = self.client.post(
            "/rag/ask",
            json={
                "question": "Which product is in the data catalog?",
                "sku": "SKU-000001",
                "simulate_delay_ms": 25,
            },
        )

        self.assertEqual(response.status_code, 200)

    def test_anthropic_reports_provider_usage(self) -> None:
        with (
            patch.object(app_module, "LLM_PROVIDER", "anthropic"),
            patch.object(
                app_module,
                "_call_anthropic",
                new=AsyncMock(
                    return_value=("Provider-generated answer", 120, 35)
                ),
            ),
        ):
            response = self.client.post(
                "/rag/ask",
                json={"question": "How are provider tokens measured?"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["model"], app_module.MODEL_NAME)
        self.assertEqual(body["usage"]["input_tokens"], 120)
        self.assertEqual(body["usage"]["output_tokens"], 35)
        self.assertEqual(body["usage"]["estimated_cost_usd"], 0.000039)


if __name__ == "__main__":
    unittest.main()
