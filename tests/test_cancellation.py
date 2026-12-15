"""Verify cancellation waits for the SDK thread before releasing process ownership."""
import asyncio
import threading
import unittest

from radio_client import owned_call


class CancellationTests(unittest.IsolatedAsyncioTestCase):
    """Test the actual blocking-call bridge rather than mirroring its implementation."""

    async def test_cancel_does_not_abandon_native_worker(self):
        """A cancelled connect cannot return while its SDK worker can still create a session."""
        started, release, finished = threading.Event(), threading.Event(), threading.Event()

        def operation():
            """Hold a native fixture open until the test explicitly releases it."""
            started.set()
            release.wait(2)
            finished.set()

        task = asyncio.create_task(owned_call(operation))
        await asyncio.to_thread(started.wait, 1)
        task.cancel()
        await asyncio.sleep(.05)
        self.assertFalse(task.done())
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(finished.is_set())


if __name__ == '__main__':
    unittest.main()
