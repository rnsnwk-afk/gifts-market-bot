import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from handlers import business
from storage import Store


class FakeBot:
    def __init__(self):
        self.edits = []
        self.messages = []

    async def get_business_connection(self, connection_id):
        return SimpleNamespace(is_enabled=True, user=SimpleNamespace(id=1))

    async def edit_message_text(self, **kwargs):
        self.edits.append(kwargs)
        return True

    async def send_message(self, *args, **kwargs):
        self.messages.append((args, kwargs))
        return SimpleNamespace(message_id=99)


class OfferFlowTest(unittest.TestCase):
    def test_accept_edits_once_without_sending_duplicate(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "bot.sqlite3")
            offer = store.create_offer(
                buyer_id=1,
                buyer_label="buyer",
                seller_id=2,
                seller_label="seller",
                nft_link="https://t.me/nft/AstralShard-1060",
                price="7777 ⭐",
                locale="ru",
            )
            store.bind_offer_message(offer.id, 2, 10, "connection")
            original_store = business.STORE
            original_sync = business.sync_admin_offer
            business.STORE = store

            async def skip_admin_sync(bot, updated_offer):
                return None

            business.sync_admin_offer = skip_admin_sync
            try:
                answers = []

                async def answer(*args, **kwargs):
                    answers.append((args, kwargs))

                callback = SimpleNamespace(
                    id="callback",
                    data="offer:accept:ru",
                    from_user=SimpleNamespace(id=2),
                    message=SimpleNamespace(
                        chat=SimpleNamespace(id=2, type="private"),
                        message_id=10,
                        business_connection_id="connection",
                        text='Offer <a href="https://t.me/nft/AstralShard-1060">NFT</a>',
                    ),
                    answer=answer,
                )
                bot = FakeBot()
                asyncio.run(business.decide_offer(callback, bot))
                self.assertEqual(len(bot.edits), 1)
                self.assertEqual(bot.messages, [])
                if business.temporary_offer_text("original") == ".":
                    self.assertEqual(bot.edits[0]["text"], ".")
                    self.assertIsNone(bot.edits[0]["link_preview_options"])
                    self.assertIsNotNone(bot.edits[0]["reply_markup"])
                else:
                    self.assertTrue(bot.edits[0]["link_preview_options"].show_above_text)
                self.assertEqual(store.get_offer(offer.id).status, "accepted")
                self.assertTrue(answers)
            finally:
                business.STORE = original_store
                business.sync_admin_offer = original_sync


if __name__ == "__main__":
    unittest.main()
