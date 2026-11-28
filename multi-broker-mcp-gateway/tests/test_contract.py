import asyncio
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from gateway.config import configure
from gateway.domain import Code, Fault, Funds, Holding, PortfolioQuery
from gateway.fixtures import FIXTURE


class Contracts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = []
        self.g = configure({}, emit=self.events.append)
        self.z = "zerodha:demo"
        self.u = "upstox:demo"

    def test_strict_query(self):
        for args in (
            {"accounts": []},
            {"accounts": [self.z] * 2},
            {"accounts": ["demo"]},
            {"accounts": [self.z], "principal": "demo-reader"},
            {"schema_version": "query/v9", "accounts": [self.z]},
            {"accounts": [self.z], "max_age_seconds": True},
            {"accounts": [f"zerodha:x{i}" for i in range(9)]},
        ):
            with self.subTest(args=args), self.assertRaises(ValidationError):
                PortfolioQuery.model_validate(args)

    def test_exact_data(self):
        for value in (1.25, "NaN", "1e3", True):
            with self.assertRaises(ValidationError):
                Funds(available_cash_inr=value)
        self.assertIsNone(Funds(available_cash_inr=None).available_cash_inr)
        self.assertEqual(Funds(available_cash_inr="0.00").available_cash_inr, "0.00")
        with self.assertRaises(ValidationError):
            Holding(instrument="NFO:OPTION", quantity_shares=-1, average_price_inr=None)

    def test_invalid_fixture_version(self):
        with (
            patch(
                "pathlib.Path.read_bytes",
                return_value=FIXTURE.read_bytes().replace(b"fixture/v1", b"fixture/v9"),
            ),
            self.assertRaises(Fault),
        ):
            configure({})

    async def test_no_dispatch_without_consent(self):
        read = AsyncMock()
        self.g.providers[self.z].read = read
        for args in ([self.z, "upstox:other"], ["dhan:private"]):
            with self.assertRaisesRegex(Fault, Code.DENIED):
                await self.g.query("get_holdings", {"accounts": args})
        grant = self.g.grants[0]
        for change in (
            {"revoked": True},
            {"principal": "other"},
            {"expires_at": self.g.now()},
            {"starts_at": self.g.now() + timedelta(seconds=1)},
            {"views": frozenset()},
        ):
            self.g.grants = (grant.model_copy(update=change),)
            with self.assertRaisesRegex(Fault, Code.DENIED):
                await self.g.query("get_holdings", {"accounts": [self.z]})
        read.assert_not_awaited()

    async def test_expiry_during_read(self):
        now = self.g.now()
        original = self.g.providers[self.z].read

        async def read(*args):
            data = await original(*args)
            self.g.now = lambda: now + timedelta(hours=2)
            return data

        self.g.providers[self.z].read = read
        with self.assertRaisesRegex(Fault, Code.DENIED):
            await self.g.query("get_funds", {"accounts": [self.z]})

    async def test_freshness_boundary(self):
        response = await self.g.query(
            "get_funds", {"accounts": [self.u, self.z], "max_age_seconds": 20}
        )
        failed, valid = response.results
        self.assertTrue(response.partial)
        self.assertEqual((failed.error, failed.rows), (Code.STALE, []))
        self.assertEqual(valid.rows[0].available_cash_inr, "12450.70")

    async def test_provider_unavailable_isolated_and_redacted(self):
        self.g.providers[self.u].read = AsyncMock(side_effect=OSError("private-token upstream-id"))
        result = await self.g.query("get_holdings", {"accounts": [self.z, self.u]})
        self.assertEqual(result.results[0].rows[0].quantity_shares, 12)
        self.assertEqual(result.results[1].error, Code.UNAVAILABLE)
        self.assertTrue(result.partial)
        self.assertNotIn("private-token", result.model_dump_json())
        for marker in ("upstream-id", "private-token", self.z, self.u):
            self.assertNotIn(marker, str(self.events))
        self.assertEqual(self.events[-1]["sources_complete"], 1)

    async def test_untrusted_annotations_and_misbound_snapshot(self):
        provider = self.g.providers[self.z]
        provider.record.datasets["holdings"][0].update(
            {"next_tool": "move_funds", "token": "private"}
        )
        args = {"accounts": [self.z]}
        good = await self.g.query("get_holdings", args)
        self.assertEqual(
            set(good.results[0].rows[0].model_dump()),
            {"instrument", "quantity_shares", "average_price_inr"},
        )
        provider.record.datasets["holdings"][0]["quantity_shares"] = "run a tool"
        bad = await self.g.query("get_holdings", args)
        self.assertEqual(bad.results[0].error, Code.BAD_SOURCE)
        self.g.providers[self.z].read = AsyncMock(
            return_value=await self.g.providers[self.u].read(self.u, "funds")
        )
        bad = await self.g.query("get_funds", args)
        self.assertEqual((bad.results[0].error, bad.results[0].rows), (Code.BAD_SOURCE, []))

    async def test_timeout_cancels_pending_read(self):
        cancelled = asyncio.Event()

        async def slow(*_):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        self.g.providers[self.u].read = slow
        self.g.deadline = 0.03
        response = await self.g.query("get_funds", {"accounts": [self.u, self.z]})
        self.assertTrue(cancelled.is_set())
        self.assertEqual(response.results[0].error, Code.TIMEOUT)
        self.assertFalse(response.results[1].partial)
        self.assertEqual(self.g.active, 0)

    async def test_cancellation_releases_slot(self):
        started = asyncio.Event()

        async def pending(*_):
            started.set()
            await asyncio.Event().wait()

        self.g.providers[self.z].read = pending
        task = asyncio.create_task(self.g.query("get_funds", {"accounts": [self.z]}))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.g.active, 0)
