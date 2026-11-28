import json
from unittest import TestCase
from unittest.mock import patch

from fo_margin.domain import Error
from fo_margin.previews import KitePreview
from fo_margin.service import Engine
from tests.support import live_inputs, market


class PreviewContract(TestCase):
    def test_deny_configuration_and_routing(self):
        env, mapped, req = live_inputs()
        for change in [
            {"KITE_PREVIEW_AUTHORIZED": "no"},
            {"TRADING_MODE": "paper"},
            {"KITE_ACCESS_TOKEN": ""},
        ]:
            with self.assertRaises(Error):
                KitePreview(dict(env, **change))
        with self.assertRaises(Error):
            Engine(env)
        with patch("http.client.HTTPSConnection") as conn:
            for snapshot, code in [
                (market(), "PERMISSION_DENIED"),
                (
                    mapped.model_copy(
                        update={
                            "contracts": [
                                mapped.contracts[0].model_copy(update={"kite_symbol": None})
                            ]
                        }
                    ),
                    "UNSUPPORTED_CAPABILITY",
                ),
            ]:
                with self.assertRaises(Error) as err:
                    KitePreview(env).preview(req, snapshot)
                self.assertEqual(err.exception.code, code)
            conn.assert_not_called()

    @patch("http.client.HTTPSConnection")
    def test_only_preview_wire_contract(self, conn):
        env, snapshot, req = live_inputs()
        client = conn.return_value
        response = client.getresponse.return_value
        response.status = 200
        response.read.return_value = (
            b'{"status":"success","data":{"initial":{"total":967.335},"final":{"total":235.014}}}'
        )
        adapter = KitePreview(env)
        result = adapter.preview(req, snapshot)
        self.assertEqual((result["initial_paise"], result["required_paise"]), (96734, 23501))
        conn.assert_called_once_with("api.kite.trade", timeout=3)
        method, path = client.request.call_args.args
        self.assertEqual((method, path), ("POST", "/margins/basket?consider_positions=false"))
        self.assertEqual(
            json.loads(client.request.call_args.kwargs["body"]),
            [
                dict(
                    exchange="NFO",
                    tradingsymbol="NIFTYDEMO25000CE",
                    variety="regular",
                    product="NRML",
                    order_type="MARKET",
                    transaction_type="SELL",
                    quantity=50,
                )
            ],
        )
        with self.assertRaises(Error) as err:
            adapter.preview(req, snapshot)
        self.assertEqual(err.exception.code, "RATE_LIMITED")
        client.request.assert_called_once()

    @patch("http.client.HTTPSConnection")
    def test_errors_are_closed_and_redacted(self, conn):
        env, snapshot, req = live_inputs()
        response = conn.return_value.getresponse.return_value
        for status, body, code in [
            (301, b"", "SOURCE_UNAVAILABLE"),
            (403, b"private", "PERMISSION_DENIED"),
            (429, b"", "RATE_LIMITED"),
            (503, b"", "SOURCE_UNAVAILABLE"),
            (200, b"{}", "SOURCE_UNAVAILABLE"),
            (200, b"x" * 65537, "SOURCE_UNAVAILABLE"),
        ]:
            with self.subTest(status=status):
                response.status = status
                response.read.return_value = body
                with self.assertRaises(Error) as err:
                    KitePreview(env).preview(req, snapshot)
                self.assertEqual(err.exception.code, code)
                self.assertNotIn("private", str(err.exception))
        self.assertEqual(conn.return_value.request.call_count, 6)

    @patch("fo_margin.previews.time.sleep")
    def test_transport_retry_bound(self, sleep):
        env, snapshot, req = live_inputs()
        adapter = KitePreview(env)
        with (
            patch.object(adapter, "_post", side_effect=TimeoutError) as send,
            self.assertRaises(Error) as err,
        ):
            adapter.preview(req, snapshot)
        self.assertEqual(err.exception.code, "SOURCE_UNAVAILABLE")
        self.assertEqual(send.call_count, 2)
        sleep.assert_called_once_with(1)
