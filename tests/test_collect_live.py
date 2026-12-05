import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from collect_live import archive, discover, polling_delay, run_cycle


class CollectorTests(unittest.TestCase):
    def test_raw_body_round_trip_with_provenance_and_unique_names(self):
        body = b'{ "data": {"stations": []}, "ttl": 60 }\n'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first = archive(root, "station_status", body, {"requested_url": "https://example.org/feed"})
            second = archive(root, "station_status", body, {})
            self.assertNotEqual(first, second)
            self.assertEqual(gzip.decompress(first.read_bytes()), body)
            metadata = json.loads(first.with_name(first.name.replace(".json.gz", ".metadata.json")).read_bytes())
            self.assertEqual(metadata["sha256"], hashlib.sha256(body).hexdigest())
            self.assertFalse(list(root.rglob("*.partial")))

    def test_feed_discovery_supports_both_index_shapes(self):
        feeds = [{"name": name, "url": "https://example.org/" + name} for name in ("station_status", "station_information")]
        for data in ({"en": {"feeds": feeds}}, {"feeds": feeds}):
            self.assertEqual(discover({"data": data})["station_status"], "https://example.org/station_status")

    def test_missing_required_feed_is_not_silently_accepted(self):
        with self.assertRaises(ValueError):
            discover({"data": {"feeds": []}})

    def test_polling_respects_source_ttl(self):
        self.assertEqual(polling_delay({"ttl": 120}, 30), 120)
        self.assertEqual(polling_delay({"ttl": 0}, 30), 30)
        with self.assertRaises(ValueError):
            polling_delay({"ttl": -1}, 30)

    @patch("collect_live.fetch")
    def test_first_cycle_discovers_and_fetches_all_feeds(self, mocked_fetch):
        listing = [{"name": name, "url": "https://example.org/" + name}
                   for name in ("station_status", "station_information", "system_regions")]
        mocked_fetch.side_effect = [{"data": {"feeds": listing}}, {}, {}, {}]
        feeds = {"gbfs": "https://example.org/index"}
        next_fetch = {}
        self.assertEqual(run_cycle(Path("unused"), feeds, next_fetch, 30, 900, 0), 4)
        self.assertEqual(mocked_fetch.call_count, 4)
        self.assertEqual(len(next_fetch), 4)

    @patch("collect_live.fetch")
    def test_one_feed_failure_does_not_block_other_feed(self, mocked_fetch):
        mocked_fetch.side_effect = [OSError("simulated source outage"), {"ttl": 60}]
        feeds = {name: "https://example.org/" + name for name in ("station_status", "station_information")}
        due = {}
        with self.assertLogs("gbfs", level="ERROR"):
            successes = run_cycle(Path("unused"), feeds, due, 30, 900, 0)
        self.assertEqual(successes, 1)
        self.assertEqual(mocked_fetch.call_count, 2)
        self.assertEqual(set(due), set(feeds))


if __name__ == "__main__":
    unittest.main()
