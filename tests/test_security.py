"""Тесты авторизации (allowlist) и дедупликации сообщений."""
from __future__ import annotations

from src.security import AccessControl, MessageDeduplicator
from tests.conftest import CHANNEL_ID, USER_ID
from tests.fakes import FakeChat, FakeMessage, FakeUser


def make_access() -> AccessControl:
    return AccessControl({USER_ID}, {CHANNEL_ID})


class TestGroupAdmins:
    def test_group_admin_authorized(self):
        access = AccessControl({USER_ID}, {CHANNEL_ID}, allow_admins=True)
        access.set_admins_provider(lambda cid: {777} if cid == CHANNEL_ID else set())
        message = FakeMessage(
            chat=FakeChat(id=CHANNEL_ID, type="supergroup"), from_user=FakeUser(id=777)
        )
        assert access.authorize(message) is True

    def test_non_admin_still_denied(self):
        access = AccessControl({USER_ID}, {CHANNEL_ID}, allow_admins=True)
        access.set_admins_provider(lambda cid: {777})
        message = FakeMessage(
            chat=FakeChat(id=CHANNEL_ID, type="supergroup"), from_user=FakeUser(id=999)
        )
        assert access.authorize(message) is False

    def test_admin_can_message_bot_privately(self):
        access = AccessControl({USER_ID}, {CHANNEL_ID}, allow_admins=True)
        access.set_admins_provider(lambda cid: {777} if cid == CHANNEL_ID else set())
        message = FakeMessage(
            chat=FakeChat(id=777, type="private"), from_user=FakeUser(id=777)
        )
        assert access.authorize(message) is True

    def test_provider_failure_falls_back_to_allowlist(self):
        access = AccessControl({USER_ID}, {CHANNEL_ID}, allow_admins=True)
        access.set_admins_provider(lambda cid: None)  # API недоступен
        message = FakeMessage(
            chat=FakeChat(id=CHANNEL_ID, type="supergroup"), from_user=FakeUser(id=777)
        )
        assert access.authorize(message) is False

    def test_disabled_flag_keeps_old_behaviour(self):
        access = AccessControl({USER_ID}, {CHANNEL_ID}, allow_admins=False)
        access.set_admins_provider(lambda cid: {777})
        message = FakeMessage(
            chat=FakeChat(id=CHANNEL_ID, type="supergroup"), from_user=FakeUser(id=777)
        )
        assert access.authorize(message) is False


class TestAccessControl:
    def test_private_chat_allowed_user(self):
        access = make_access()
        message = FakeMessage(chat=FakeChat(id=USER_ID, type="private"), from_user=FakeUser(id=USER_ID))
        assert access.authorize(message) is True

    def test_private_chat_stranger_denied(self):
        access = make_access()
        message = FakeMessage(chat=FakeChat(id=999, type="private"), from_user=FakeUser(id=999))
        assert access.authorize(message) is False

    def test_channel_in_allowlist_anonymous_admin(self):
        # Ключевой кейс канала: у постов канала from_user отсутствует
        access = make_access()
        message = FakeMessage(chat=FakeChat(id=CHANNEL_ID, type="channel"), from_user=None)
        assert access.authorize(message) is True

    def test_channel_not_in_allowlist_denied(self):
        access = make_access()
        message = FakeMessage(chat=FakeChat(id=-100999, type="channel"), from_user=None)
        assert access.authorize(message) is False

    def test_group_in_allowlist_allowed_user(self):
        access = make_access()
        message = FakeMessage(chat=FakeChat(id=CHANNEL_ID, type="supergroup"), from_user=FakeUser(id=USER_ID))
        assert access.authorize(message) is True

    def test_group_in_allowlist_stranger_denied(self):
        access = make_access()
        message = FakeMessage(chat=FakeChat(id=CHANNEL_ID, type="supergroup"), from_user=FakeUser(id=999))
        assert access.authorize(message) is False

    def test_group_not_in_allowlist_denied_even_for_allowed_user(self):
        access = make_access()
        message = FakeMessage(chat=FakeChat(id=-100777, type="supergroup"), from_user=FakeUser(id=USER_ID))
        assert access.authorize(message) is False

    def test_empty_chat_allowlist_denies_all_channels(self):
        access = AccessControl({USER_ID}, set())
        message = FakeMessage(chat=FakeChat(id=CHANNEL_ID, type="channel"), from_user=None)
        assert access.authorize(message) is False


class TestMessageDeduplicator:
    KEY = (CHANNEL_ID, 42)

    def test_first_acquire_succeeds_second_blocked(self):
        dedup = MessageDeduplicator(ttl_seconds=60)
        assert dedup.try_acquire(self.KEY) is True
        assert dedup.try_acquire(self.KEY) is False

    def test_release_failed_allows_retry(self):
        dedup = MessageDeduplicator(ttl_seconds=60)
        dedup.try_acquire(self.KEY)
        dedup.release_failed(self.KEY)
        assert dedup.try_acquire(self.KEY) is True

    def test_release_done_blocks_until_ttl(self):
        dedup = MessageDeduplicator(ttl_seconds=100)
        dedup.try_acquire(self.KEY)
        dedup.release_done(self.KEY)
        assert dedup.try_acquire(self.KEY) is False

    def test_done_entry_expires_after_ttl(self):
        now = [0.0]
        dedup = MessageDeduplicator(ttl_seconds=100, clock=lambda: now[0])
        dedup.try_acquire(self.KEY)
        dedup.release_done(self.KEY)
        assert dedup.try_acquire(self.KEY) is False
        now[0] = 101.0  # TTL истёк
        assert dedup.try_acquire(self.KEY) is True

    def test_distinct_messages_do_not_block_each_other(self):
        dedup = MessageDeduplicator(ttl_seconds=60)
        assert dedup.try_acquire((CHANNEL_ID, 1)) is True
        assert dedup.try_acquire((CHANNEL_ID, 2)) is True
