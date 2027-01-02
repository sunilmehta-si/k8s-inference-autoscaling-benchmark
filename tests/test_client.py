import unittest

from inference_autoscaling_bench import client, cluster
from inference_autoscaling_bench.workload import Request
from tests.fakes import FakeModelServer


def trace(*rows):
    return [Request(i, *row) for i, row in enumerate(rows)]


class BodyTests(unittest.TestCase):
    def test_the_request_pins_both_ends_of_the_response_length(self):
        import json
        payload = json.loads(client.body(Request(0, 1.0, 5, 40), "m"))
        self.assertEqual((payload["max_tokens"], payload["min_tokens"]), (40, 40))
        self.assertTrue(payload["stream"] and payload["stream_options"]["include_usage"])
        self.assertEqual(payload["messages"][0]["content"].split(), ["a"] * 5)

    def test_the_prompt_has_the_requested_number_of_words(self):
        self.assertEqual(len(client.prompt_for(600).split()), 600)


class RunTests(unittest.TestCase):
    def test_a_stream_is_timed_to_its_first_chunk(self):
        with FakeModelServer(first_token_s=0.2, chunk_s=0.0) as server:
            [result] = client.run(server.url, "m", trace((0.0, 7, 3)), lead_s=0.0)
        self.assertTrue(result.ok)
        self.assertGreaterEqual(result.ttft_s, 0.2)
        self.assertLess(result.ttft_s, 1.0)
        self.assertGreaterEqual(result.e2e_s, result.ttft_s)
        self.assertEqual((result.output_chunks, result.prompt_tokens, result.completion_tokens), (3, 7, 3))
        self.assertEqual((result.requested_prompt_tokens, result.requested_output_tokens), (7, 3))

    def test_requests_are_sent_at_their_arrival_times_and_in_trace_order(self):
        with FakeModelServer() as server:
            results = client.run(server.url, "m", trace((0.0, 5, 1), (0.3, 5, 1), (0.6, 5, 1)), lead_s=0.0)
        self.assertEqual([r.index for r in results], [0, 1, 2])
        self.assertEqual([r.scheduled_s for r in results], [0.0, 0.3, 0.6])
        for r in results:
            self.assertLess(r.lateness_s, 0.15)

    def test_a_slow_answer_does_not_delay_the_next_request(self):
        # Open loop: the second request is sent on schedule while the first is still waiting for its first token.
        with FakeModelServer(first_token_s=0.6) as server:
            results = client.run(server.url, "m", trace((0.0, 5, 1), (0.1, 5, 1)), lead_s=0.0)
        self.assertLess(results[1].lateness_s, 0.15)
        self.assertGreaterEqual(results[1].ttft_s, 0.6)

    def test_an_error_status_is_a_failure_with_its_reason(self):
        with FakeModelServer(status=503) as server:
            [result] = client.run(server.url, "m", trace((0.0, 5, 1)), lead_s=0.0)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, 503)
        self.assertIn("overloaded", result.error)
        self.assertIsNone(result.ttft_s)

    def test_a_server_that_is_not_there_is_a_failure_not_a_crash(self):
        [result] = client.run("http://127.0.0.1:9", "m", trace((0.0, 5, 1)), timeout=2, lead_s=0.0)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, 0)
        self.assertTrue(result.error)

    def test_a_burst_of_forty_requests_all_arrive(self):
        with FakeModelServer(first_token_s=0.05) as server:
            results = client.run(server.url, "m", trace(*[(0.0, 5, 1)] * 40), lead_s=0.0)
            self.assertEqual(len(server.requests), 40)
        self.assertTrue(all(r.ok for r in results))

    def test_an_error_event_in_the_stream_is_a_failure(self):
        # Some content arrived, then the server failed: the status was already 200, so vLLM reports it as an event.
        error = b'data: {"error": {"message": "engine died", "type": "InternalServerError", "code": 500}}\n\ndata: [DONE]\n\n'
        with FakeModelServer(tail=error) as server:
            [result] = client.run(server.url, "m", trace((0.0, 5, 3)), lead_s=0.0)
        self.assertFalse(result.ok)
        self.assertEqual(result.output_chunks, 3)
        self.assertIn("the stream reported an error: engine died", result.error)

    def test_an_event_that_is_not_a_chunk_is_a_failure_not_a_half_finished_result(self):
        for event in (b"data: [1]\n\n", b'data: "x"\n\n', b'data: {"choices": ["x"]}\n\n', b'data: {"choices": 3}\n\n'):
            with self.subTest(event=event), FakeModelServer(tail=event) as server:
                [result] = client.run(server.url, "m", trace((0.0, 5, 2)), lead_s=0.0)
                self.assertFalse(result.ok)
                self.assertIn("not a chat completion chunk", result.error)
                self.assertIsNotNone(result.e2e_s)

    def test_a_choice_whose_delta_is_not_an_object_is_a_failure(self):
        # After two good chunks, a delta that is a string raised AttributeError, which the thread did not catch: the
        # result stayed as it stood, status 200 with a first token and no error, and counted as answered.
        for event in (b'data: {"choices": [{"delta": "x"}]}\n\n', b'data: {"choices": [{"delta": ["a"]}]}\n\n'):
            with self.subTest(event=event), FakeModelServer(tail=event) as server:
                [result] = client.run(server.url, "m", trace((0.0, 5, 2)), lead_s=0.0)
                self.assertFalse(result.ok)
                self.assertIn("not a chat completion chunk", result.error)
                self.assertIsNotNone(result.e2e_s)

    def test_a_stream_cut_short_is_a_failure(self):
        # A pod that is killed mid-answer closes the connection. Without chunked encoding that reads as the end of the
        # stream, and 3 of the 40 tokens asked for were an answered request.
        with FakeModelServer(chunks=3, cut=True) as server:
            [result] = client.run(server.url, "m", trace((0.0, 5, 40)), lead_s=0.0)
        self.assertEqual((result.status, result.output_chunks), (200, 3))
        self.assertFalse(result.ok)
        self.assertIn("ended before [DONE]", result.error)

    def test_a_stream_of_keep_alives_times_out(self):
        # The timeout was the socket's, which any byte resets: behind a gateway that sends ": keep-alive" comments while
        # the server is stuck, the request never ended, and the run waits for every request.
        with FakeModelServer(keepalive_s=3.0) as server:
            [result] = client.run(server.url, "m", trace((0.0, 5, 1)), timeout=0.5, lead_s=0.0)
        self.assertFalse(result.ok)
        self.assertIn("no data in the stream for 0.5 s, only keep-alives", result.error)
        self.assertLess(result.e2e_s, 2.0)
        with FakeModelServer(keepalive_s=0.3) as server:         # for less than the timeout they are only a slow start
            [result] = client.run(server.url, "m", trace((0.0, 5, 1)), timeout=1.5, lead_s=0.0)
        self.assertTrue(result.ok)

    def test_a_usage_count_that_is_not_a_whole_number_fails_its_request_and_not_the_run(self):
        # Stored as it came, a string went into client_summary's sums once the whole trace had been replayed.
        for usage, name in (({"prompt_tokens": "5", "completion_tokens": 2}, "prompt_tokens"),
                            ({"prompt_tokens": 5, "completion_tokens": [2]}, "completion_tokens"),
                            ({"prompt_tokens": 5, "completion_tokens": -2}, "completion_tokens")):
            with self.subTest(usage=usage), FakeModelServer(usage=usage) as server:
                results = client.run(server.url, "m", trace((0.0, 5, 2)), lead_s=0.0)
                self.assertEqual(cluster.client_summary(results)["failed"], 1)
                self.assertIn(f"usage.{name} is not a whole number", results[0].error)
        with FakeModelServer(usage={"prompt_tokens": 5, "completion_tokens": None}) as server:      # an absent count is fine
            [result] = client.run(server.url, "m", trace((0.0, 5, 2)), lead_s=0.0)
        self.assertTrue(result.ok)

    def test_a_timeout_no_socket_takes_is_refused_before_anything_is_sent(self):
        # --timeout 0 made every socket non-blocking, so every request of the trace failed, one by one over its half
        # hour; inf was an OverflowError in each thread, a failure without a reason.
        with FakeModelServer() as server:
            for timeout in (0.0, -1.0, float("nan"), float("inf")):
                with self.subTest(timeout=timeout), self.assertRaisesRegex(ValueError, "timeout must be a positive, finite"):
                    client.run(server.url, "m", trace((0.0, 5, 1)), timeout=timeout, lead_s=0.0)
            self.assertEqual(server.requests, [])

    def test_a_non_http_endpoint_is_refused(self):
        with self.assertRaises(ValueError):
            client.run("https://example.com", "m", trace((0.0, 5, 1)))


if __name__ == "__main__":
    unittest.main()
