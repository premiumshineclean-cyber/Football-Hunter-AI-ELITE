from football_hunter import service as S
from football_hunter.db import models as D
from football_hunter.db.session import session_scope


def test_user_model_uses_discord_identity_only():
    assert hasattr(D.User, "discord_id")
    assert not hasattr(D.User, "telegram_id")


def test_get_user_persists_discord_snowflake():
    with session_scope() as session:
        user = S.get_user(session, 987654321012345678)
        assert user.discord_id == 987654321012345678
        assert session.query(D.User).count() == 1
