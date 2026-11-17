"""
ทดสอบว่าบอตตอบผ่าน DM เท่านั้น: คำสั่งในห้องรวมตอบใน DM + แจ้งสั้น ๆ ในห้อง,
ข้อความธรรมดาในห้องรวมถูกเมิน, ส่ง DM ไม่ได้ (Forbidden) แจ้งให้เปิดรับ DM
"""

import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock

import discord

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("TYPHOON_API_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("DISCORD_TOKEN", "test")

import main  # noqa: E402


def make_user(user_id=1):
    user = MagicMock()
    user.id = user_id
    dm = MagicMock()
    dm.send = AsyncMock()
    user.create_dm = AsyncMock(return_value=dm)
    return user, dm


def forbidden():
    return discord.Forbidden(MagicMock(status=403, reason="x"), "Cannot send")


class OpenDmTests(unittest.TestCase):

    def test_success_sends_dm_and_notice(self):
        user, dm = make_user()
        room = MagicMock()
        room.send = AsyncMock()

        result = asyncio.run(main.open_dm(user, room, "hi"))

        self.assertIs(result, dm)
        dm.send.assert_awaited_once_with("hi")
        room.send.assert_awaited_once_with(main.DM_NOTICE_MESSAGE)

    def test_forbidden_notifies_room(self):
        user, dm = make_user()
        dm.send.side_effect = forbidden()
        room = MagicMock()
        room.send = AsyncMock()

        result = asyncio.run(main.open_dm(user, room, "hi"))

        self.assertIsNone(result)
        room.send.assert_awaited_once_with(main.DM_FORBIDDEN_MESSAGE)


class BeforeInvokeTests(unittest.TestCase):

    def make_ctx(self, guild):
        user, dm = make_user()
        ctx = MagicMock()
        ctx.guild = guild
        ctx.author = user
        ctx.message.content = "!warmup"
        ctx.message.channel.send = AsyncMock()
        return ctx, dm

    def test_guild_command_is_routed_to_dm(self):
        ctx, dm = self.make_ctx(guild=object())

        asyncio.run(main.route_command_to_dm(ctx))

        self.assertIs(ctx.dm_channel, dm)
        ctx.message.channel.send.assert_awaited_once_with(
            main.DM_NOTICE_MESSAGE
        )

    def test_guild_command_aborts_when_dm_forbidden(self):
        ctx, dm = self.make_ctx(guild=object())
        dm.send.side_effect = forbidden()

        with self.assertRaises(main.DMUnavailable):
            asyncio.run(main.route_command_to_dm(ctx))

        ctx.message.channel.send.assert_awaited_once_with(
            main.DM_FORBIDDEN_MESSAGE
        )

    def test_dm_command_needs_no_routing(self):
        ctx, dm = self.make_ctx(guild=None)

        asyncio.run(main.route_command_to_dm(ctx))

        dm.send.assert_not_awaited()
        ctx.message.channel.send.assert_not_awaited()


class PrivateContextTests(unittest.TestCase):

    def make_ctx(self):
        ctx = main.PrivateContext.__new__(main.PrivateContext)
        ctx.message = MagicMock()
        ctx.message.channel.send = AsyncMock()
        return ctx

    def test_send_goes_to_dm_when_routed(self):
        ctx = self.make_ctx()
        ctx.dm_channel = MagicMock()
        ctx.dm_channel.send = AsyncMock()

        asyncio.run(ctx.send("x"))

        ctx.dm_channel.send.assert_awaited_once_with("x")
        ctx.message.channel.send.assert_not_awaited()
        self.assertIs(ctx.channel, ctx.dm_channel)

    def test_forbidden_mid_send_notifies_room(self):
        ctx = self.make_ctx()
        ctx.dm_channel = MagicMock()
        ctx.dm_channel.send = AsyncMock(side_effect=forbidden())

        with self.assertRaises(main.DMUnavailable):
            asyncio.run(ctx.send("x"))

        ctx.message.channel.send.assert_awaited_once_with(
            main.DM_FORBIDDEN_MESSAGE
        )


class OnMessageTests(unittest.TestCase):

    def test_plain_guild_message_is_ignored(self):
        message = MagicMock()
        message.author.bot = False
        message.author.id = 99
        message.guild = object()
        message.content = "สวัสดี"
        message.channel.send = AsyncMock()
        main.pending_learning_sessions[99] = {"phase": "EVALUATION_QP"}

        try:
            asyncio.run(main.on_message(message))
        finally:
            main.pending_learning_sessions.pop(99, None)

        message.channel.send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
