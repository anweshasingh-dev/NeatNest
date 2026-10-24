from http.client import IncompleteRead
import json
import os
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler

import ollama_client as client


class ResponseValidationTests(unittest.TestCase):
    def setUp(self):
        self.files = [
            {"name": "report.txt", "extension": ".txt", "size": "1 B"},
            {"name": "photo.jpg", "extension": ".jpg", "size": "2 B"},
        ]
        self.rows = [
            {"filename": "report.txt", "category": "Documents"},
            {"filename": "photo.jpg", "category": "Images"},
        ]

    def test_valid_reordered_response(self):
        content = json.dumps({"suggestions": list(reversed(self.rows))})
        self.assertEqual(client.validate_suggestions(content, self.files), {
            "report.txt": "Documents", "photo.jpg": "Images",
        })

    def test_all_seven_categories_and_unicode_names(self):
        categories = ("Documents", "Images", "Videos", "Audio", "Archives", "Code", "Miscellaneous")
        files = [{"name": f"caf\u00e9 & \u6587\u4ef6 {index}", "extension": "No extension"} for index in range(7)]
        rows = [{"filename": file["name"], "category": category} for file, category in zip(files, categories)]
        self.assertEqual(
            client.validate_suggestions(json.dumps({"suggestions": rows}), files),
            {row["filename"]: row["category"] for row in rows},
        )

    def test_malformed_json_and_wrong_top_level_are_rejected(self):
        for content in ("not json", "```json\n{}\n```", "{", "null", "[]", "{}", '"text"', None, 7):
            with self.subTest(content=content), self.assertRaises(client.SuggestionError):
                client.validate_suggestions(content, self.files)

    def test_wrong_shape_and_extra_fields_are_rejected(self):
        invalid = [
            {"suggestions": None}, {"suggestions": {}},
            {"suggestions": self.rows, "extra": True},
            {"suggestions": [self.rows[0], None]},
            {"suggestions": [self.rows[0], {"filename": "photo.jpg"}]},
            {"suggestions": [self.rows[0], {**self.rows[1], "destination": "other"}]},
        ]
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(client.SuggestionError):
                client.validate_suggestions(json.dumps(data), self.files)

    def test_unknown_categories_and_wrong_types_are_rejected(self):
        for category in ("Photos", "documents", "Documents ", "<script>", [], {}, None, 1, True):
            rows = [self.rows[0], {"filename": "photo.jpg", "category": category}]
            with self.subTest(category=category), self.assertRaises(client.SuggestionError):
                client.validate_suggestions(json.dumps({"suggestions": rows}), self.files)
        for filename in ([], {}, None, 1, True):
            rows = [self.rows[0], {"filename": filename, "category": "Images"}]
            with self.subTest(filename=filename), self.assertRaises(client.SuggestionError):
                client.validate_suggestions(json.dumps({"suggestions": rows}), self.files)

    def test_missing_duplicate_extra_or_invented_filenames_are_rejected(self):
        cases = [
            [], self.rows[:1], [self.rows[0], self.rows[0]],
            self.rows + [{"filename": "extra.txt", "category": "Documents"}],
            [self.rows[0], {"filename": "invented.jpg", "category": "Images"}],
            [self.rows[0], {"filename": "PHOTO.JPG", "category": "Images"}],
            [self.rows[0], {"filename": "../photo.jpg", "category": "Images"}],
        ]
        for rows in cases:
            with self.subTest(rows=rows), self.assertRaises(client.SuggestionError):
                client.validate_suggestions(json.dumps({"suggestions": rows}), self.files)

    def test_duplicate_json_keys_and_non_json_constants_are_rejected(self):
        for content in (
            '{"suggestions": [], "suggestions": []}',
            '{"suggestions": [{"filename": "report.txt", "filename": "photo.jpg", "category": "Images"}]}',
            '{"suggestions": NaN}', '{"suggestions": Infinity}',
        ):
            with self.subTest(content=content), self.assertRaises(client.SuggestionError):
                client.validate_suggestions(content, self.files)


class OllamaRequestTests(unittest.TestCase):
    def setUp(self):
        configuration = patch.dict(os.environ, {
            "NEATNEST_OLLAMA_URL": client.DEFAULT_URL,
            "NEATNEST_OLLAMA_MODEL": client.DEFAULT_MODEL,
        })
        configuration.start()
        self.addCleanup(configuration.stop)
        transport = patch.object(client, "build_opener")
        self.builder = transport.start()
        self.addCleanup(transport.stop)
        self.opener = self.builder.return_value
        self.files = [{
            "name": "report.txt", "extension": ".txt", "size": "PRIVATE_SIZE",
            "path": "PRIVATE_DIRECTORY", "contents": "PRIVATE_FILE_CONTENTS",
        }]
        self.local_info = {"model_info": {"general.architecture": "qwen2"}}
        self.answer = {
            "done": True, "done_reason": "stop",
            "message": {"content": json.dumps({"categories": {"file_0": "Documents"}})},
        }

    def response(self, data):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps(data).encode()
        return response

    def prepare_success(self):
        self.opener.open.side_effect = [self.response(self.local_info), self.response(self.answer)]

    def test_sends_only_names_and_extensions_with_schema_to_local_api(self):
        self.prepare_success()
        self.assertEqual(client.suggest_organization(self.files), {"report.txt": "Documents"})
        show_call, chat_call = self.opener.open.call_args_list
        show_request = show_call.args[0]
        self.assertEqual(show_request.full_url, client.DEFAULT_URL + "/api/show")
        self.assertNotIn(b"report.txt", show_request.data)
        request = chat_call.args[0]
        self.assertEqual(request.full_url, client.DEFAULT_URL + "/api/chat")
        self.assertEqual(request.get_method(), "POST")
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], client.DEFAULT_MODEL)
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["format"]["type"], "object")
        self.assertEqual(payload["format"]["properties"]["categories"]["properties"]["file_0"]["enum"], list(client.CATEGORIES))
        self.assertEqual(json.loads(payload["messages"][1]["content"]), {"files": [{"id": "file_0", "filename": "report.txt", "extension": ".txt"}]})
        for sensitive in (b"PRIVATE_SIZE", b"PRIVATE_DIRECTORY", b"PRIVATE_FILE_CONTENTS"):
            self.assertNotIn(sensitive, request.data)
        self.assertNotIn("tools", payload)
        self.assertEqual(chat_call.kwargs["timeout"], client.REQUEST_TIMEOUT)
        handlers = self.builder.call_args.args
        self.assertIsInstance(handlers[0], ProxyHandler)
        self.assertEqual(handlers[0].proxies, {})
        self.assertIsInstance(handlers[1], client._NoRedirect)

    def test_documented_defaults_and_environment_model_override(self):
        for configured in (None, "different-local-model:3b"):
            with self.subTest(model=configured), patch.dict(os.environ):
                if configured is None:
                    os.environ.pop("NEATNEST_OLLAMA_MODEL", None)
                    os.environ.pop("NEATNEST_OLLAMA_URL", None)
                else:
                    os.environ["NEATNEST_OLLAMA_MODEL"] = configured
                self.prepare_success()
                client.suggest_organization(self.files)
                payload = json.loads(self.opener.open.call_args.args[0].data)
                self.assertEqual(payload["model"], configured or client.DEFAULT_MODEL)

    def test_localhost_and_ipv6_endpoint_configuration(self):
        for configured, expected in (
            ("http://localhost:12345/", "http://127.0.0.1:12345"),
            ("http://[::1]:11435", "http://[::1]:11435"),
        ):
            with self.subTest(url=configured), patch.dict(os.environ, {"NEATNEST_OLLAMA_URL": configured}):
                self.prepare_success()
                client.suggest_organization(self.files)
                self.assertEqual(self.opener.open.call_args.args[0].full_url, expected + "/api/chat")

    def test_remote_and_ambiguous_endpoints_are_rejected_before_network_access(self):
        for url in (
            "https://example.com", "http://192.168.1.10:11434", "http://0.0.0.0:11434",
            "http://localhost.example.com:11434", "http://user:password@localhost:11434",
            "http://127.0.0.1:11434/proxy", "http://127.0.0.1:11434?host=remote",
            "http://127.0.0.1:11434#fragment", "http://127.0.0.1:99999", "http://127.0.0.1:0", "",
        ):
            with self.subTest(url=url), patch.dict(os.environ, {"NEATNEST_OLLAMA_URL": url}), self.assertRaises(client.SuggestionError):
                client.suggest_organization(self.files)
        self.builder.assert_not_called()

    def test_cloud_or_empty_model_name_is_rejected_before_network_access(self):
        for model in ("", "  ", "gpt-oss:120b-cloud", "cloud/model"):
            with self.subTest(model=model), patch.dict(os.environ, {"NEATNEST_OLLAMA_MODEL": model}), self.assertRaises(client.SuggestionError):
                client.suggest_organization(self.files)
        self.builder.assert_not_called()

    def test_cloud_alias_or_unverified_model_never_receives_filenames(self):
        for metadata in (
            {**self.local_info, "remote_host": "https://external.example"},
            {**self.local_info, "remote_model": "remote-model"}, {}, {"model_info": {}}, {"model_info": []},
        ):
            with self.subTest(metadata=metadata):
                self.opener.open.reset_mock()
                self.opener.open.side_effect = [self.response(metadata)]
                with self.assertRaises(client.SuggestionError):
                    client.suggest_organization(self.files)
                self.assertEqual(self.opener.open.call_count, 1)
                self.assertNotIn(b"report.txt", self.opener.open.call_args.args[0].data)

    def test_unavailable_ollama_timeout_and_interrupted_response_are_friendly(self):
        for failure in (URLError("PRIVATE_DETAIL"), ConnectionRefusedError("PRIVATE_DETAIL"), TimeoutError("PRIVATE_DETAIL"), IncompleteRead(b"partial")):
            with self.subTest(error=type(failure)):
                self.opener.open.side_effect = failure
                with self.assertRaises(client.SuggestionError) as caught:
                    client.suggest_organization(self.files)
                self.assertNotIn("PRIVATE_DETAIL", str(caught.exception))
                self.assertNotIn("Traceback", str(caught.exception))

    def test_http_errors_are_friendly(self):
        for status in (400, 403, 404, 500, 503):
            with self.subTest(status=status):
                failure = HTTPError(client.DEFAULT_URL + "/api/show", status, "PRIVATE_DETAIL", {}, None)
                self.opener.open.side_effect = failure
                with self.assertRaises(client.SuggestionError) as caught:
                    client.suggest_organization(self.files)
                self.assertNotIn("PRIVATE_DETAIL", str(caught.exception))
                if status == 404:
                    self.assertIn("model is unavailable", str(caught.exception))

    def test_redirects_are_blocked(self):
        with self.assertRaises(client.SuggestionError):
            client._NoRedirect().redirect_request(None, None, 307, "redirect", {}, "https://external.example")

    def test_invalid_api_envelopes_and_incomplete_answers_are_rejected(self):
        for body in (
            [], {"error": "PRIVATE_DETAIL"}, {"done": False}, {"done": True},
            {"done": True, "message": []},
            {**self.answer, "done_reason": "length"},
            {"done": True, "message": {"content": "not-json"}},
        ):
            with self.subTest(body=body):
                self.opener.open.side_effect = [self.response(self.local_info), self.response(body)]
                with self.assertRaises(client.SuggestionError):
                    client.suggest_organization(self.files)

    def test_invalid_json_bytes_and_oversized_responses_are_rejected(self):
        for raw in (b"not-json", b"\xff", b"x" * (client.MAX_RESPONSE_BYTES + 1)):
            response = self.response({})
            response.read.return_value = raw
            self.opener.open.side_effect = [response]
            with self.subTest(size=len(raw)), self.assertRaises(client.SuggestionError):
                client.suggest_organization(self.files)

    def test_empty_files_do_not_contact_ollama(self):
        self.assertEqual(client.suggest_organization([]), {})
        self.builder.assert_not_called()


if __name__ == "__main__":
    unittest.main()
