import unittest
from unittest.mock import patch

from requests import Response
from grid_minion import GridDownloadBudget, GridRateLimitError, GridRestClient


def response(status=200, **headers):
    result = Response()
    result.status_code = status
    result.headers.update(headers)
    result._content = b""
    result._content_consumed = True
    return result


class DownloadBudgetTest(unittest.TestCase):
    @patch("grid_minion.rest_client.time.monotonic", return_value=100)
    @patch("grid_minion.rest_client.time.sleep")
    @patch("requests.Session.request")
    def test_redirect_shared_between_clients(self, request, sleep, clock):
        budget = GridDownloadBudget()
        first = GridRestClient("test", budget=budget)
        second = GridRestClient("test", budget=budget)
        final = response()
        final.history = [
            response(301, **{"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "12"})
        ]
        request.side_effect = [final, response(), response()]
        first._request("GET", "/file")
        sleep.assert_not_called()
        clock.return_value += 4
        second._request("GET", "/next")
        first._request("GET", "/last")
        sleep.assert_called_once_with(8)

    @patch("grid_minion.rest_client.time.monotonic", return_value=100)
    @patch("grid_minion.rest_client.time.sleep")
    @patch("requests.Session.request")
    def test_exhausted_retries_still_pause_next_download(self, request, sleep, clock):
        client = GridRestClient("test", max_retries=1)
        request.side_effect = [response(429, **{"Retry-After": "30"}), response()]
        with self.assertRaises(GridRateLimitError):
            client._request("GET", "/limited")
        client._request("GET", "/file")
        sleep.assert_called_once_with(30)

    @patch("grid_minion.rest_client.time.monotonic", return_value=100)
    @patch("grid_minion.rest_client.time.sleep")
    @patch("requests.Session.request")
    def test_429_waits_once(self, request, sleep, clock):
        client = GridRestClient("test")
        request.side_effect = [response(429, **{"Retry-After": "9"}), response()]
        client._request("GET", "/file")
        sleep.assert_called_once_with(9)

    def test_list_and_raw_contract(self):
        client = GridRestClient("test")
        with patch.object(client, "_request", return_value=response()) as req:
            req.return_value._content = b'{"i":1}\n\n{"i":2}'
            self.assertEqual(client.get_riot_livestats("series"), [{"i": 1}, {"i": 2}])
            self.assertTrue(req.call_args.kwargs["stream"])
            self.assertEqual(
                client.get_riot_livestats("series", parse_json=False),
                '{"i":1}\n\n{"i":2}',
            )
        with patch.object(client, "_request", return_value=None):
            self.assertIsNone(client.get_riot_livestats("series"))
