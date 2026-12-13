"""Protocol regressions; run with python -m unittest discover -s tests -v."""
import asyncio
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch


# Load the protocol without importing Home Assistant's integration entry point.
package = types.ModuleType("temzit_protocol_tests")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/temzit")]
sys.modules[package.__name__] = package
api = importlib.import_module(f"{package.__name__}.api")


def frame(kind, settings=None):
    result = bytearray(64)
    result[0] = kind
    if settings is not None:
        result[2:28] = settings
    result[62:64] = sum(result[:62]).to_bytes(2, "little")
    return bytes(result)


class Controller(api.TemzitApiClient):
    """Emulate the CFG format in java/SimpleClient.java, not command 0x32."""

    def __init__(self):
        super().__init__("test.invalid")
        self.config = bytearray.fromhex(
            "01 10 28 00 f6 e7 05 23 00 09 0a 05 00 01 06 13 59 0f 03 00 00 00 0f 00 00 05"
        )
        self.sent = []
        self.ignore_write = False
        self.corrupt_cutoff = False
        self.fail_ack = False
        self.silent_ack = False
        self.fail_readback = False
        self.bad_initial_frame = False

    async def _request(self, payload, expected_types, *, allow_empty=False):
        self.sent.append(payload)
        await asyncio.sleep(0)
        if payload == b"\x34\x00":
            if self.fail_readback and len(self.sent) > 1:
                raise api.TemzitApiClientCommunicationError("readback unavailable")
            if self.bad_initial_frame:
                return frame(1, self.config)
            return frame(2, self.config)
        if payload[0] != 0x35:
            raise AssertionError(f"Unexpected command: {payload.hex()}")
        assert len(payload) == 32
        assert payload[1] == 26
        assert payload[28:31] == bytes(3)
        assert payload[31] == sum(payload[:31]) % 256
        if not self.ignore_write:
            self.config[:] = payload[2:28]
        if self.corrupt_cutoff:
            self.config[5] = 45
        if self.fail_ack:
            raise api.TemzitApiClientCommunicationError("lost acknowledgement")
        return None if self.silent_ack else frame(1)


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_control_changes_only_its_byte(self):
        for method, argument, offset, value in (
            ("set_target_temperature", 45, 2, 45),
            ("set_target_hotwater_temperature", 50, 7, 50),
            ("set_hvac_mode", "off", 0, 0),
            ("set_compressor_power_limit", 5, 9, 5),
            ("set_compressor_power_limit", 0, 9, 0),
        ):
            with self.subTest(method=method, argument=argument):
                client = Controller()
                expected = client.config.copy()
                cutoff = expected[5]
                expected[offset] = value
                await getattr(client, method)(argument)
                self.assertEqual(client.config, expected)
                self.assertEqual(client.config[5], cutoff)
                self.assertEqual([p[0] for p in client.sent], [0x34, 0x35, 0x34])

    async def test_unchanged_value_does_not_write_flash(self):
        client = Controller()
        await client.set_compressor_power_limit(9)
        self.assertEqual(client.sent, [b"\x34\x00"])

    async def test_state_ack_does_not_prove_limit_was_saved(self):
        client = Controller()
        client.ignore_write = True
        with self.assertRaisesRegex(api.TemzitApiClientCommunicationError, r"\[9\]"):
            await client.set_compressor_power_limit(5)
        self.assertEqual(sum(p[0] == 0x35 for p in client.sent), 1)

    async def test_wrong_cutoff_is_detected_even_if_limit_was_saved(self):
        client = Controller()
        client.corrupt_cutoff = True
        with self.assertRaisesRegex(api.TemzitApiClientCommunicationError, r"\[5\]"):
            await client.set_compressor_power_limit(5)
        self.assertEqual(sum(p[0] == 0x35 for p in client.sent), 1)

    async def test_missing_ack_uses_readback_without_rewriting(self):
        for mode in ("fail_ack", "silent_ack"):
            with self.subTest(mode=mode):
                client = Controller()
                setattr(client, mode, True)
                await client.set_compressor_power_limit(5)
                self.assertEqual(client.config[9], 5)
                self.assertEqual([p[0] for p in client.sent], [0x34, 0x35, 0x34])

    async def test_unavailable_readback_reports_unknown_outcome(self):
        client = Controller()
        client.fail_readback = True
        with self.assertRaisesRegex(api.TemzitApiClientCommunicationError, "unknown"):
            await client.set_compressor_power_limit(5)

    async def test_invalid_initial_configuration_never_writes(self):
        client = Controller()
        client.bad_initial_frame = True
        with self.assertRaises(api.TemzitApiClientCommunicationError):
            await client.set_compressor_power_limit(5)
        self.assertEqual(client.sent, [b"\x34\x00"])

    async def test_concurrent_controls_preserve_both_changes(self):
        client = Controller()
        cutoff = client.config[5]
        await asyncio.gather(
            client.set_target_temperature(45), client.set_compressor_power_limit(5)
        )
        self.assertEqual(client.config[2], 45)
        self.assertEqual(client.config[9], 5)
        self.assertEqual(client.config[5], cutoff)
        self.assertEqual([p[0] for p in client.sent], [0x34, 0x35, 0x34] * 2)

    async def test_invalid_controls_never_contact_device(self):
        client = Controller()
        for value in (True, -1, 10, 5.0, "50"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                await client.set_compressor_power_limit(value)
        self.assertEqual(client.sent, [])


class FrameTests(unittest.IsolatedAsyncioTestCase):
    async def test_skip_wrong_type_and_checksum_and_assemble_tcp_fragments(self):
        client = api.TemzitApiClient("test.invalid")
        good = frame(2, Controller().config)
        corrupt = bytearray(good)
        corrupt[7] ^= 1
        reader = asyncio.StreamReader()
        reader.feed_data(frame(1) + corrupt + good[:13])

        async def feed_remaining():
            await asyncio.sleep(0)
            reader.feed_data(good[13:])
            reader.feed_eof()

        feed = asyncio.create_task(feed_remaining())
        actual = await client._read_valid_packet(reader, frozenset({2}))
        await feed
        self.assertEqual(actual, good)

    async def test_partial_frame_is_not_an_empty_ack(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b"\x01\x00")
        reader.feed_eof()
        with self.assertRaises(api.TemzitApiClientCommunicationError):
            await api.TemzitApiClient("test.invalid")._read_valid_packet(
                reader, frozenset({1}), allow_empty=True
            )

    async def test_tcp_sessions_are_serialized_and_paced(self):
        client = api.TemzitApiClient("test.invalid")
        active = 0

        async def exchange(*args, **kwargs):
            nonlocal active
            self.assertEqual(active, 0)
            active += 1
            await original_sleep(0)
            active -= 1
            return frame(1)

        original_sleep = asyncio.sleep
        client._exchange = exchange
        with patch.object(api.asyncio, "sleep", new_callable=AsyncMock) as sleep:
            await asyncio.gather(client.fetch_data(), client.fetch_data())
        sleep.assert_awaited_once()
        self.assertGreater(sleep.await_args.args[0], 0)
        self.assertLessEqual(sleep.await_args.args[0], 2)

    def test_settings_reject_short_bad_checksum_and_wrong_type(self):
        good = frame(2, Controller().config)
        for bad in (b"", good[:32], bytes(64), frame(1)):
            with self.subTest(data=bad[:4]), self.assertRaises(api.TemzitApiClientCommunicationError):
                api.temzit_settings(bad)

    def test_active_limit_comes_from_full_state_byte_54(self):
        data = bytearray(frame(1))
        data[52] = 45  # Target water temperature is a different field.
        data[54] = 9
        self.assertEqual(api.temzit_state(data).compressor_limit_index, 9)


class ReadRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_state_recovers_from_two_refused_connections(self):
        client = api.TemzitApiClient("test.invalid")
        refused = api.TemzitApiClientCommunicationError("Connection refused")
        client._exchange = AsyncMock(side_effect=[refused, refused, frame(1)])
        with patch.object(api.asyncio, "sleep", new_callable=AsyncMock) as sleep:
            state = await client.fetch_data()
        self.assertIsInstance(state, api.temzit_state)
        self.assertEqual(client._exchange.await_count, 3)
        self.assertEqual(sleep.await_count, 2)
        self.assertTrue(all(call.args[0] > 0 for call in sleep.await_args_list))

    async def test_settings_read_recovers_without_sending_cfg(self):
        client = api.TemzitApiClient("test.invalid")
        client._exchange = AsyncMock(side_effect=[
            api.TemzitApiClientCommunicationError("No valid packet"),
            frame(2, Controller().config),
        ])
        with patch.object(api.asyncio, "sleep", new_callable=AsyncMock):
            settings = await client.fetch_settings()
        self.assertEqual(settings.data, Controller().config)
        self.assertEqual([call.args[0] for call in client._exchange.await_args_list],
                         [b"\x34\x00", b"\x34\x00"])

    async def test_real_outage_still_fails_after_three_reads(self):
        client = api.TemzitApiClient("test.invalid")
        client._exchange = AsyncMock(side_effect=api.TemzitApiClientCommunicationError("Offline"))
        with patch.object(api.asyncio, "sleep", new_callable=AsyncMock):
            with self.assertRaisesRegex(api.TemzitApiClientCommunicationError, "Offline"):
                await client.fetch_data()
        self.assertEqual(client._exchange.await_count, 3)

    async def test_cfg_write_is_not_retried_on_refused_connection(self):
        client = api.TemzitApiClient("test.invalid")
        client._exchange = AsyncMock(side_effect=api.TemzitApiClientCommunicationError("Refused"))
        with self.assertRaises(api.TemzitApiClientCommunicationError):
            await client._send_settings(api.temzit_settings(frame(2, Controller().config)))
        client._exchange.assert_awaited_once()

    async def test_post_write_refresh_recovers_without_another_flash_write(self):
        class BusyController(Controller):
            async def _request(self, payload, expected_types, *, allow_empty=False):
                if payload == b"\x30\x00":
                    self.sent.append(payload)
                    if self.sent.count(payload) == 1:
                        raise api.TemzitApiClientCommunicationError("Connection refused")
                    response = bytearray(frame(1))
                    response[54] = self.config[9]
                    response[62:64] = sum(response[:62]).to_bytes(2, "little")
                    return bytes(response)
                return await super()._request(payload, expected_types, allow_empty=allow_empty)

        client = BusyController()
        cutoff = client.config[5]
        await client.set_compressor_power_limit(8)
        state = await client.fetch_data()
        self.assertEqual(state.compressor_limit_index, 8)
        self.assertEqual(client.config[5], cutoff)
        self.assertEqual([p[0] for p in client.sent], [0x34, 0x35, 0x34, 0x30, 0x30])


if __name__ == "__main__":
    unittest.main()
