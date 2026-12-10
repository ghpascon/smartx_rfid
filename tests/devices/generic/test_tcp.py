import asyncio

import pytest
from unittest.mock import Mock, patch

from smartx_rfid.devices import TCP


class TestTCP:
    """Simple test suite for TCP class"""

    def test_create_object_default(self):
        """Test creating TCP object with default parameters"""
        # Patch default event handler used by DeviceBase
        with patch("smartx_rfid.devices._base.on_event", Mock()):
            tcp_device = TCP()

            # Check if object is instance of TCP class
            assert isinstance(tcp_device, TCP)

            # Check basic default attributes
            assert tcp_device.name == "GENERIC_TCP"
            assert tcp_device.ip == "192.168.1.101"
            assert tcp_device.port == 23
            assert tcp_device.is_connected is False

    def test_create_object_and_check_instance(self):
        """Test creating TCP object and verify it's the correct class"""
        # Patch default event handler used by DeviceBase
        with patch("smartx_rfid.devices._base.on_event", Mock()):
            tcp_device = TCP(
                name="TEST_TCP",
                ip="192.168.1.100",
                port=4001,
            )

            # Check if object is instance of TCP class
            assert isinstance(tcp_device, TCP)

            # Check basic attributes
            assert tcp_device.name == "TEST_TCP"
            assert tcp_device.ip == "192.168.1.100"
            assert tcp_device.port == 4001
            assert tcp_device.is_connected is False

    def test_event_type_default_and_invalid(self):
        with patch("smartx_rfid.devices._base.on_event", Mock()):
            assert TCP().event_type == "receive"
            assert TCP(event_type="  ").event_type == "receive"
            assert TCP(event_type="scan").event_type == "scan"

    @pytest.mark.asyncio
    async def test_received_lines_use_event_type(self):
        events = []
        tcp_device = TCP(event_type="scan")
        tcp_device.on_event = lambda device, event_type, data=None: events.append((event_type, data))

        reader = asyncio.StreamReader()
        reader.feed_data(b"line-1\nline-2")
        tcp_device.reader = reader

        task = asyncio.create_task(tcp_device.receive_data())
        await asyncio.sleep(0.4)  # second line is flushed by the read timeout
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert events == [("scan", "line-1"), ("scan", "line-2")]


if __name__ == "__main__":
    pytest.main([__file__])
