from datetime import timedelta
from unittest import TestCase
from unittest.mock import patch

from pydantic import ValidationError

from fo_margin.domain import Error, MarginRequest, Market
from fo_margin.service import REPLAY_TIME, Engine
from tests.support import example, market


class Boundaries(TestCase):
    def test_malformed_inputs(self):
        for qty in [True, 0, -50, 1.5, "50", 1_000_001]:
            with self.subTest(qty=qty), self.assertRaises(ValidationError):
                body = example()
                body["legs"][0]["quantity"] = qty
                MarginRequest.model_validate(body)
        for change in [
            dict(schema_version="0"),
            dict(legs=[]),
            dict(action="order"),
            dict(legs=example()["legs"] * 2),
            dict(constraint={"max_added_lots": 5}),
        ]:
            with self.subTest(change=change), self.assertRaises(ValidationError):
                MarginRequest.model_validate(dict(example(), **change))

    def test_validation_precedes_any_quote(self):
        with (
            patch("fo_margin.service.modeled") as model,
            patch("fo_margin.previews.PreviewBook.preview") as preview,
        ):
            for field, value, code in [
                ("quantity", 51, "INVALID_LOT"),
                ("instrument_id", "BAD", "UNSUPPORTED_CAPABILITY"),
            ]:
                body = example()
                body["legs"][0][field] = value
                with self.assertRaises(Error) as err:
                    Engine().evaluate(body)
                self.assertEqual(err.exception.code, code)
            model.assert_not_called()
            preview.assert_not_called()

    def test_existing_and_expired_rejected(self):
        with self.assertRaises(Error) as err:
            Engine().evaluate(dict(example(), account_mode="existing"))
        self.assertEqual(err.exception.code, "UNSUPPORTED_CAPABILITY")
        snapshot = market()
        expired = snapshot.contracts[0].model_copy(update={"expiry": snapshot.effective_date})
        with self.assertRaises(Error) as err:
            snapshot.model_copy(update={"contracts": [expired]}).validate_request(
                MarginRequest.model_validate(example()), REPLAY_TIME
            )
        self.assertEqual(err.exception.code, "STALE_INPUT")

    def test_freshness_and_identity(self):
        book = market()
        book.check_fresh(book.observed_at + timedelta(minutes=5))
        for clock in (book.observed_at, book.observed_at + timedelta(minutes=5, seconds=1)):
            with self.assertRaises(Error):
                book.check_fresh(clock)
        for overwrite in [
            dict(contracts=book.contracts * 2),
            dict(observed_at="2026-11-23T04:30:00"),
            dict(ingested_at=book.observed_at - timedelta(seconds=1)),
        ]:
            with self.assertRaises(ValidationError):
                Market.model_validate(dict(book.model_dump(), **overwrite))
