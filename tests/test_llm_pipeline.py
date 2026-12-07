from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

from astroreport import llm_client as llm
from astroreport.models import FetchResult, Paper, PaperSummary, TopicGroup
from astroreport.pipeline import finalize_highlights, normalize_and_order_groups, run_daily_pipeline


def llm_response(data):
    return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(data, ensure_ascii=False)}}]}


class LlmAndPipelineTests(unittest.TestCase):
    def setUp(self):
        self.paper = Paper(
            id="2610.13200",
            title="Detailed study of HD 219134",
            summary="Asteroseismic modeling of a K dwarf.",
            authors=["Jérôme Bétrisey"],
            primary_category="astro-ph.SR",
            categories=["astro-ph.SR", "astro-ph.EP"],
            link="https://arxiv.org/abs/2610.13200",
            pdf_link="https://arxiv.org/pdf/2610.13200.pdf",
        )

    def test_openai_terra_and_luna_parameters_and_strict_schema(self):
        replies = [
            {
                "items": [{
                    "id": "https://arxiv.org/abs/2610.13200v1",
                    "focus_area": "恒星磁场",
                    "relevance": "high",
                    "summary": "星震反演精确约束了 HD 219134 的半径、年龄与磁制动演化。",
                    "keywords": ["星震学", "磁制动"],
                    "facilities": ["TESS"],
                }]
            },
            {
                "global_summary": "Jérôme Bétrisey 团队利用星震反演约束了 K 矮星 HD 219134 的磁制动演化。",
                "highlights": [{"id": "2610.13200", "why_it_matters": "精确校准磁制动与行星大气演化"}],
                "groups": [{"label": "恒星磁场", "intro": "恒星磁场与磁制动", "is_focus": True, "indices": [1]}],
            },
        ]
        completed = [
            subprocess.CompletedProcess([], 0, json.dumps({"response": llm_response(reply)}))
            for reply in replies
        ]
        with patch.object(llm.subprocess, "run", side_effect=completed) as worker:
            actual = llm.summarize_papers(
                [self.paper],
                model="gpt-6.1-terra",
                api_key="fake-key",
                deepseek_key="backup",
                api_base="https://api.openai.com/v1",
                focus_text="恒星磁场",
            )
        self.assertFalse(actual.phase2_fallback)
        self.assertEqual(actual.summaries["2610.13200"].focus_area, "恒星磁场")
        self.assertEqual(actual.summaries["2610.13200"].facilities, ["TESS"])
        self.assertEqual(actual.highlights[0].why_it_matters, "精确校准磁制动与行星大气演化")
        self.assertEqual(actual.groups[0].paper_ids, ["2610.13200"])

        for call in worker.call_args_list:
            sent = json.loads(call.kwargs["input"])
            payload = sent["payload"]
            self.assertEqual(sent["url"], "https://api.openai.com/v1/chat/completions")
            self.assertEqual(payload["model"], "gpt-6.1-terra")
            self.assertEqual(payload["max_completion_tokens"], 8192)
            self.assertEqual(payload["reasoning_effort"], "none")
            self.assertEqual(payload["response_format"]["type"], "json_schema")
            self.assertNotIn("temperature", payload)
            self.assertNotIn("max_tokens", payload)
            self.assertNotIn("fake-key", " ".join(call.args[0]))

    def test_deepseek_takes_over_when_quota_expires_in_either_phase(self):
        phase1 = llm_response({"items": [{"id": self.paper.id, "summary": "逐篇摘要"}]})
        phase2 = llm_response({"global_summary": "全局导读"})
        quota_error = RuntimeError("HTTP 429 (insufficient_quota)")
        for primary_key, replies, expected_keys in [
            ("primary", [quota_error, phase1, phase2], ["primary", "backup", "backup"]),
            ("primary", [phase1, quota_error, phase2], ["primary", "primary", "backup"]),
            ("", [phase1, phase2], ["backup", "backup"]),
        ]:
            with self.subTest(expected_keys=expected_keys), patch.object(
                llm, "_call_api", side_effect=replies
            ) as call:
                result = llm.summarize_papers(
                    [self.paper], model="primary-model", api_key=primary_key,
                    deepseek_key="backup", api_base="https://api.openai.com/v1",
                )
                self.assertEqual(result.fallback_ids, [])
                self.assertEqual(result.global_summary, "全局导读")
                self.assertEqual([c.args[1] for c in call.call_args_list], expected_keys)
                for c in call.call_args_list:
                    if c.args[1] == "backup":
                        self.assertEqual(c.args[0], llm.DEEPSEEK_URL)
                        self.assertEqual(c.args[2]["model"], llm.DEEPSEEK_MODEL)

    def test_deepseek_downgrades_schema_and_sets_thinking_disabled(self):
        payload = {"model": "deepseek-chat", "response_format": {"type": "json_schema", "json_schema": {}}}
        original = dict(payload)
        completed = subprocess.CompletedProcess([], 0, json.dumps({"response": {"ok": True}}))
        with patch.object(llm.subprocess, "run", return_value=completed) as worker:
            llm._call_api("https://api.deepseek.com/chat/completions", "fake-key", payload)
        sent = json.loads(worker.call_args.kwargs["input"])["payload"]
        self.assertEqual(sent["thinking"], {"type": "disabled"})
        self.assertEqual(sent["response_format"], {"type": "json_object"})
        self.assertEqual(payload, original)

    def test_binary_batch_split_isolates_single_failing_paper(self):
        p1 = Paper(id="2612.00001", title="Good Paper", summary="good abs")
        p2 = Paper(id="2612.00002", title="Bad Paper", summary="bad abs")

        def fake_single_batch(batch, start_idx, **_):
            if len(batch) == 2:
                raise RuntimeError("HTTP 500")
            if batch[0].id == "2612.00002":
                raise RuntimeError("HTTP 500")
            return [
                PaperSummary(
                    id="2612.00001",
                    summary="成功生成摘要。",
                    focus_area="恒星磁场",
                    relevance="high",
                    is_fallback=False,
                )
            ]

        with patch.object(llm, "_summarize_single_batch", side_effect=fake_single_batch):
            items = llm._summarize_batch_with_split(
                [p1, p2], 1, request=llm_response, focus_text=""
            )
        by_id = {x.id: x for x in items}
        self.assertFalse(by_id["2612.00001"].is_fallback)
        self.assertTrue(by_id["2612.00002"].is_fallback)

    def test_phase2_failure_builds_deterministic_groups(self):
        p1 = Paper(id="2612.00001", title="Magnetic star", summary="abs", primary_category="astro-ph.SR")
        p2 = Paper(id="2612.00002", title="Galaxy", summary="abs", primary_category="astro-ph.GA")
        phase1_ok = [
            PaperSummary(id="2612.00001", summary="磁场", focus_area="恒星磁场", relevance="high"),
            PaperSummary(id="2612.00002", summary="星系", focus_area="none", relevance="low"),
        ]
        with patch.object(llm, "_summarize_batch_with_split", return_value=phase1_ok), \
             patch.object(llm, "_summarize_global_and_groups", side_effect=RuntimeError("timeout")):
            res = llm.summarize_papers([p1, p2], model="m", api_key="k", api_base="https://api.openai.com/v1")
        self.assertTrue(res.phase2_fallback)
        self.assertEqual([g.label for g in res.groups], ["恒星磁场", "星系天体物理 (astro-ph.GA)"])
        self.assertTrue(res.groups[0].is_focus)
        self.assertFalse(res.groups[1].is_focus)

    def test_normalize_and_order_groups_prioritizes_focus_areas_and_covers_all(self):
        papers = [
            Paper(id="p1", title="Low", summary="s"),
            Paper(id="p2", title="Mag High", summary="s"),
            Paper(id="p3", title="Missing", summary="s"),
            Paper(id="p4", title="DIB", summary="s"),
        ]
        summaries = {
            "p1": PaperSummary(id="p1", summary="s", relevance="low"),
            "p2": PaperSummary(id="p2", summary="s", focus_area="恒星磁场", relevance="high"),
            "p3": PaperSummary(id="p3", summary="s", relevance="low"),
            "p4": PaperSummary(id="p4", summary="s", focus_area="DIB（弥漫星际带）", relevance="medium"),
        }
        raw_groups = [
            TopicGroup(label="星系演化", is_focus=False, paper_ids=["p1"]),
            TopicGroup(label="DIB（弥漫星际带）", is_focus=True, paper_ids=["p4"]),
            TopicGroup(label="恒星磁场", is_focus=True, paper_ids=["p2", "p2"]),  # 含重复
        ]
        groups, ordered = normalize_and_order_groups(raw_groups, papers, summaries)
        self.assertEqual([g.label for g in groups], ["恒星磁场", "DIB（弥漫星际带）", "星系演化", "其他天文"])
        self.assertEqual([p.id for p in ordered], ["p2", "p4", "p1", "p3"])

        # 无精选且 Phase 2 正常时，自动回补高相关核心论文
        hl = finalize_highlights([], ordered, summaries, phase2_fallback=False)
        self.assertEqual([h.paper_id for h in hl], ["p2", "p4"])

    def test_http_diagnostic_drops_provider_body(self):
        from urllib.error import HTTPError

        with patch(
            "sys.stdin",
            io.StringIO('{"url":"https://api.example.com","api_key":"key-123","payload":{}}'),
        ), patch.object(
            llm.urllib.request,
            "urlopen",
            side_effect=HTTPError(
                "", 429, "rate limited", {}, io.BytesIO(b'{"error":{"code":"insufficient_quota","message":"secret-msg"}}')
            ),
        ), patch("sys.stdout", new_callable=io.StringIO) as out:
            llm._request_worker()
            self.assertIn("HTTP 429 (insufficient_quota)", out.getvalue())
            self.assertNotIn("secret-msg", out.getvalue())

    def test_request_worker_local_http_and_keepalive_timeout(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/error":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b'{"error":"invalid fake-key"}')
                elif self.path == "/hang":
                    self.send_response(200)
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    try:
                        for _ in range(80):
                            self.wfile.write(b"1\r\n \r\n")
                            self.wfile.flush()
                            time.sleep(0.05)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"choices":[{"message":{"content":"ok"}}]}')

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}):
                ok = llm._call_api(url, "fake-key", {})
                self.assertEqual(ok["choices"][0]["message"]["content"], "ok")
                with self.assertRaisesRegex(RuntimeError, "HTTP 401") as err:
                    llm._call_api(url + "/error", "fake-key", {})
                self.assertNotIn("fake-key", str(err.exception))

                started = time.monotonic()
                with patch.object(llm, "REQUEST_TIMEOUT_SECONDS", 0.4):
                    with self.assertRaisesRegex(TimeoutError, "in total"):
                        llm._call_api(url + "/hang", "fake-key", {})
                self.assertLess(time.monotonic() - started, 2.5)
        finally:
            server.shutdown()
            server.server_close()

    def test_fetch_only_pipeline_has_no_side_effects(self):
        with patch("astroreport.pipeline.fetch_announcement_papers", return_value=FetchResult(papers=[self.paper], raw_count=1)), \
             patch("astroreport.pipeline.summarize_papers") as mock_llm, \
             patch("astroreport.pipeline.save_text") as mock_save, \
             patch("astroreport.pipeline.deliver_daily_email") as mock_mail:
            rc = run_daily_pipeline(fetch_only=True)
        self.assertEqual(rc, 0)
        mock_llm.assert_not_called()
        mock_save.assert_not_called()
        mock_mail.assert_not_called()


if __name__ == "__main__":
    unittest.main()
