import os
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import relay


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        relay.connections.http = None
        self.addCleanup(setattr, relay.connections, "http", None)
        self.db = Mock()
        self.event = dict(event_type="SO_APPROVED", event_id="SO_APPROVED:SO-1",
                          source_id="SO-1", recipient="B001", recipients=None,
                          occurred_at=datetime.now(timezone.utc), attempt_count=1)
        self.db.execute.return_value.fetchone.return_value = self.event

    @patch("relay.publish")
    def test_retry_keeps_original_payload_and_audience(self, publish):
        publish.side_effect = [TimeoutError(), None]
        relay.deliver(self.db, "sales", b"secret")
        self.assertEqual(self.db.execute.call_args.args[1][:3], ("RETRY", "TimeoutError", 2))
        self.event.update(attempt_count=2, recipients=["B001"], recipient="B002")
        relay.deliver(self.db, "sales", b"secret")
        self.assertEqual(publish.call_args_list[0], publish.call_args_list[1])
        self.assertEqual(publish.call_args.args[2]["recipientEmployeeNumber"], "B001")
        self.assertEqual(self.db.execute.call_args.args[1][0], "SENT")

    def test_empty_successful_poll_updates_heartbeat_but_failed_query_does_not(self):
        with tempfile.TemporaryDirectory() as temp:
            poll = Path(temp) / "poll"
            with patch.dict(os.environ, RELAY_POLL_FILE=str(poll)):
                self.db.execute.return_value.fetchone.return_value = None
                self.assertFalse(relay.deliver(self.db, "sales", b"secret"))
                self.assertTrue(poll.exists())
                os.utime(poll, (1, 1))
                self.db.execute.side_effect = relay.psycopg.OperationalError()
                with self.assertRaises(relay.psycopg.OperationalError):
                    relay.deliver(self.db, "sales", b"secret")
                self.assertEqual(poll.stat().st_mtime, 1)

    @patch("relay.publish")
    def test_poll_file_failure_does_not_strand_claim(self, publish):
        with patch.dict(os.environ, RELAY_POLL_FILE="/missing/path"), \
                patch.object(Path, "touch", side_effect=OSError), self.assertLogs(level="WARNING"):
            self.assertTrue(relay.deliver(self.db, "sales", b"secret"))
        publish.assert_called_once()
        self.assertEqual(self.db.execute.call_args.args[1][0], "SENT")

    @patch("relay.publish")
    def test_missing_recipient_never_counts_as_sent(self, publish):
        self.event.update(attempt_count=10, recipient=None)
        relay.deliver(self.db, "sales", b"secret")
        publish.assert_not_called()
        self.assertEqual(self.db.execute.call_args.args[1][0], "FAILED")

    @patch("relay.publish")
    def test_wrong_domain_never_sends(self, publish):
        relay.deliver(self.db, "inventory", b"secret")
        publish.assert_not_called()
        self.assertEqual(self.db.execute.call_args.args[1][0], "RETRY")

    @patch("relay.publish")
    def test_stale_claim_cannot_deliver(self, publish):
        self.db.execute.return_value.rowcount = 0
        relay.deliver(self.db, "sales", b"secret")
        publish.assert_not_called()
        self.assertIn("attempt_count=%s", self.db.execute.call_args.args[0])

    @patch("relay.publish")
    def test_retry_only_unconfirmed(self, publish):
        self.event.update(recipients=["A", "B", "C"])
        def send(domain, key, payload):
            if payload["recipientEmployeeNumber"] == "B":
                raise TimeoutError()
        publish.side_effect = send
        relay.deliver(self.db, "sales", b"secret")
        self.assertEqual(self.db.execute.call_args.args[1][0], "RETRY")
        publish.reset_mock(side_effect=True)
        self.event.update(attempt_count=2)
        relay.deliver(self.db, "sales", b"secret")
        publish.assert_called_once()
        self.assertEqual(publish.call_args.args[2]["recipientEmployeeNumber"], "B")
        self.assertEqual(self.db.execute.call_args.args[1][0], "SENT")

    @patch("relay.HTTPConnection")
    def test_preserves_failure_status_even_when_body_is_not_json(self, opener):
        response = opener.return_value.getresponse.return_value.__enter__.return_value
        response.status = 403
        response.read.return_value = b"Forbidden"
        with self.assertRaises(relay.HTTPError) as failure:
            relay.publish("sales", b"test", {"eventId": "id"})
        self.assertEqual(failure.exception.code, 403)
        opener.return_value.close.assert_called_once()

    @patch("relay.HTTPConnection")
    def test_reuses_connection_until_response_is_lost(self, opener):
        conn = opener.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 202
        response.read.return_value = b'{"success":true,"data":{"eventId":"id","accepted":true}}'
        for _ in range(2):
            relay.publish("sales", b"test", {"eventId": "id"})
        self.assertEqual(opener.call_count, 1)
        conn.getresponse.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            relay.publish("sales", b"test", {"eventId": "id"})
        conn.close.assert_called_once()
        self.assertIsNone(relay.connections.http)

    @patch("relay.HTTPConnection")
    def test_requires_accepted_matching_receipt(self, opener):
        response = opener.return_value.getresponse.return_value.__enter__.return_value
        response.status = 202
        response.read.return_value = b'{"success":true,"data":{"eventId":"other","accepted":true}}'
        with self.assertRaises(ValueError):
            relay.publish("sales", b"test", {"eventId": "id"})


if __name__ == "__main__":
    unittest.main()
