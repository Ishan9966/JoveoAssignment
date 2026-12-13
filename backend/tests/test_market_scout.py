import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.app.graph import (
    ANALYSIS_BATCH_SIZE,
    ANALYSIS_DESCRIPTION_LIMIT,
    MarketNarrative,
    NarrativeInsight,
    _compact_batch,
    dispatch_batches,
    graph,
    prepare_batches,
    route_clarity,
    route_sufficiency,
)
from backend.app.main import app
from backend.app.postings import annualized_salary, normalize_and_deduplicate, normalize_posting, relevant_postings
from backend.app.schemas import BatchAnalysis, ClarityAssessment, HiringRequest, SearchPlan, SkillMention


class PostingNormalizationTests(unittest.TestCase):
    def test_normalizes_deduplicates_and_preserves_prediction_flag(self):
        raw = {
            "id": "job-1",
            "title": "Data Analyst",
            "company": {"display_name": "Example Co"},
            "location": {"display_name": "Bangalore"},
            "salary_min": 600000,
            "salary_max": 900000,
            "salary_is_predicted": 0,
        }
        postings = normalize_and_deduplicate([raw, raw], "INR")
        self.assertEqual(len(postings), 1)
        self.assertFalse(postings[0].salary_is_predicted)
        self.assertEqual(annualized_salary(postings[0]), (600000, 900000))

    def test_hourly_salary_is_annualized_and_predicted_flag_is_parsed(self):
        posting = normalize_posting({
            "id": "job-2",
            "title": "Analyst",
            "salary_min": 10,
            "salary_max": 20,
            "salary_period": "hourly",
            "salary_is_predicted": "1",
        }, "INR")
        self.assertIsNotNone(posting)
        self.assertTrue(posting.salary_is_predicted)
        self.assertEqual(annualized_salary(posting), (20800, 41600))

    def test_relevance_uses_approved_title_variants(self):
        postings = normalize_and_deduplicate([
            {"id": "1", "title": "Data Analyst"},
            {"id": "2", "title": "Senior Data Analyst"},
            {"id": "3", "title": "Civil Engineer"},
        ], "INR")
        matched = relevant_postings(postings, ["Data Analyst"])
        self.assertEqual({posting.title for posting in matched}, {"Data Analyst", "Senior Data Analyst"})


class GraphRoutingTests(unittest.TestCase):
    def test_graph_compiles_with_required_human_and_batch_nodes(self):
        node_names = set(graph.get_graph().nodes)
        self.assertTrue({"clarification", "approve_plan", "analyse_batch", "aggregate_results"}.issubset(node_names))

    def test_clarity_routes_only_when_questions_are_pending(self):
        self.assertEqual(route_clarity({"pending_clarification_questions": ["Which specialty?"]}), "clarification")
        self.assertEqual(route_clarity({"pending_clarification_questions": []}), "plan_search")

    def test_sparse_results_broaden_twice_then_continue(self):
        state = {
            "search_plan": {"title_variants": ["Data Analyst"], "location": "Bangalore", "target_count": 100},
            "posting_count": 5,
            "retry_count": 0,
        }
        self.assertEqual(route_sufficiency(state), "broaden_search")
        state["retry_count"] = 2
        self.assertEqual(route_sufficiency(state), "prepare_batches")

    def test_send_dispatches_each_analysis_batch(self):
        batches = [[{"id": str(index)}] for index in range(3)]
        sends = dispatch_batches({"batches": batches})
        self.assertEqual(len(sends), 3)
        self.assertTrue(all(send.node == "analyse_batch" for send in sends))

    def test_analysis_batches_and_descriptions_stay_within_request_limits(self):
        postings = [
            {"id": str(index), "description": "x" * (ANALYSIS_DESCRIPTION_LIMIT + 50)}
            for index in range(ANALYSIS_BATCH_SIZE * 2 + 1)
        ]
        prepared = prepare_batches({"relevant_postings": postings})
        batches = prepared["batches"]
        compact = _compact_batch(batches[0])

        self.assertEqual([len(batch) for batch in batches], [ANALYSIS_BATCH_SIZE, ANALYSIS_BATCH_SIZE, 1])
        self.assertEqual(sum(map(len, batches)), len(postings))
        self.assertTrue(all(len(item["description"]) == ANALYSIS_DESCRIPTION_LIMIT for item in compact))


class ApiSmokeTests(unittest.TestCase):
    def test_health_endpoint(self):
        with TestClient(app) as client:
            response = client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_clear_request_pauses_for_plan_then_returns_a_report(self):
        client = TestClient(app)
        postings = [
            {
                "id": f"job-{index}",
                "title": "Data Analyst",
                "company": {"display_name": "Example Analytics"},
                "location": {"display_name": "Bangalore"},
                "description": "SQL and Python required.",
                "salary_min": 600000,
                "salary_max": 900000,
                "salary_is_predicted": 0,
            }
            for index in range(5)
        ]
        with patch("backend.app.graph._llm", side_effect=lambda: FakeLLM()), patch(
            "backend.app.graph.search_adzuna_jobs",
            new=FakeAdzunaTool(postings),
        ):
            started = client.post("/research", json={"request": {"role": "Data Analyst", "location": "Bangalore"}})
            self.assertEqual(started.status_code, 202, started.text)
            pending = started.json()
            self.assertEqual(pending["status"], "awaiting_plan_approval")
            self.assertEqual(pending["interrupt"]["type"], "search_plan_approval")

            completed = client.post(
                f"/research/{pending['run_id']}/resume",
                json={"response": {"action": "approve"}},
            )
        self.assertEqual(completed.status_code, 200, completed.text)
        report = completed.json()["report"]
        self.assertEqual(completed.json()["status"], "completed")
        self.assertEqual(report["metrics"]["relevant_postings"], 5)
        self.assertEqual(report["recommendations"]["salary_currency"], "INR")
        self.assertIn("The Adzuna API", completed.json()["report_markdown"])

    def test_ambiguous_request_resumes_and_records_the_answer(self):
        client = TestClient(app)
        with patch("backend.app.graph._llm", side_effect=lambda: FakeLLM()):
            started = client.post("/research", json={"request": {"role": "Engineer", "location": "India"}})
            self.assertEqual(started.status_code, 202, started.text)
            pending = started.json()
            self.assertEqual(pending["status"], "awaiting_clarification")
            self.assertEqual(pending["interrupt"]["type"], "clarification")

            resumed = client.post(
                f"/research/{pending['run_id']}/resume",
                json={"response": {"answers": ["Software engineering, Bangalore"]}},
            )
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.assertEqual(resumed.json()["status"], "awaiting_plan_approval")
        self.assertEqual(resumed.json()["request"]["role"], "Software Engineer")
        self.assertEqual(resumed.json()["request"]["location"], "Bangalore")


class FakeStructuredOutput:
    def __init__(self, schema):
        self.schema = schema

    def invoke(self, messages):
        content = messages[-1].content
        if self.schema is ClarityAssessment:
            request = HiringRequest.model_validate_json(content)
            if request.role == "Engineer" or request.location == "India":
                return ClarityAssessment(is_clear=False, questions=["Which engineering specialty and city should I search?"])
            return ClarityAssessment(is_clear=True)
        if self.schema is HiringRequest:
            data = json.loads(content)
            request = HiringRequest.model_validate(data["request"]).model_dump()
            answer = " ".join(data.get("answers", []))
            if "software" in answer.lower():
                request["role"] = "Software Engineer"
            if "bangalore" in answer.lower():
                request["location"] = "Bangalore"
            return HiringRequest.model_validate(request)
        if self.schema is SearchPlan:
            request = HiringRequest.model_validate_json(content)
            return SearchPlan(
                title_variants=[request.role, f"Senior {request.role}"],
                location=request.location,
                target_count=20,
            )
        if self.schema is BatchAnalysis:
            data = json.loads(content)
            posting_ids = [str(item["id"]) for item in data]
            return BatchAnalysis(skill_mentions=[SkillMention(skill="SQL", posting_ids=posting_ids)])
        if self.schema is MarketNarrative:
            return MarketNarrative(
                summary="The sample contains current postings for this role and location.",
                insights=[NarrativeInsight(finding="SQL appears in the sampled requirements.", evidence_metric="top_skill")],
                outlook_label="Competitive",
                outlook_reason="The posting sample shows active demand; candidate supply was not directly measured.",
            )
        raise AssertionError(f"Unexpected structured schema: {self.schema}")


class FakeLLM:
    def with_structured_output(self, schema, **kwargs):
        return FakeStructuredOutput(schema)

    def bind_tools(self, tools, **kwargs):
        return self

    def invoke(self, messages):
        return SimpleNamespace(tool_calls=[{"args": {"what": "Data Analyst", "where": "Bangalore"}}])


class FakeAdzunaTool:
    def __init__(self, postings):
        self.postings = postings

    def invoke(self, args):
        return json.dumps({"postings": self.postings, "retrieved": len(self.postings)})


if __name__ == "__main__":
    unittest.main()
