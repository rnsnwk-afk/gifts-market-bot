import sqlite3
import tempfile
import unittest
from pathlib import Path

from storage import Store


class StoreTransitionsTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = Store(Path(self.temp_dir.name) / "bot.sqlite3")

    def test_offer_transition_is_conditional_and_recorded_once(self):
        offer = self.store.create_offer(
            buyer_id=1,
            buyer_label="buyer",
            seller_id=2,
            seller_label="seller",
            nft_link="https://t.me/nft/AstralShard-1060",
            price="7777 ⭐",
            locale="ru",
        )
        self.store.bind_offer_message(offer.id, 2, 10, "connection", rich_mode=True)
        self.assertEqual(self.store.get_offer(offer.id).rich_mode, 1)

        accepted = self.store.set_offer_status(offer.id, "accepted", expected_status="sent")
        self.assertIsNotNone(accepted)
        self.assertIsNone(
            self.store.set_offer_status(offer.id, "declined", expected_status="sent")
        )
        self.assertEqual(self.store.get_offer(offer.id).status, "accepted")
        with sqlite3.connect(self.store.path) as connection:
            events = connection.execute(
                "SELECT status FROM offer_events WHERE offer_id = ? ORDER BY id", (offer.id,)
            ).fetchall()
        self.assertEqual(events, [("sent",), ("accepted",)])

    def test_paid_access_is_granted_only_once(self):
        self.store.add_access_payment("invoice", 42, "https://example.com/pay")
        self.assertEqual(self.store.finish_access_payment("invoice", paid=True), 42)
        self.assertIsNone(self.store.finish_access_payment("invoice", paid=True))
        self.assertTrue(self.store.is_active(42))

    def test_existing_database_gains_rich_mode_column(self):
        with sqlite3.connect(self.store.path) as connection:
            connection.execute("ALTER TABLE offer_log RENAME TO offer_log_new")
            connection.execute(
                """CREATE TABLE offer_log AS SELECT id, buyer_id, buyer_label,
                   seller_id, seller_label, nft_link, price, locale, status,
                   chat_id, message_id, admin_message_id,
                   seller_confirmation_message_id, business_connection_id,
                   created_at, updated_at FROM offer_log_new"""
            )
            connection.execute("DROP TABLE offer_log_new")
        migrated = Store(self.store.path)
        with sqlite3.connect(migrated.path) as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(offer_log)")}
        self.assertIn("rich_mode", columns)


if __name__ == "__main__":
    unittest.main()
