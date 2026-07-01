"""
tests/test_notifications.py — Mixtape

Tests for notification creation. In particular, this is a regression test for
Issue #4: rating a friend's song must notify that song's original sharer.
"""

import pytest
from app import create_app, db
from models import User, Song, Notification
from services.notification_service import rate_song


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def sharer_and_song(app):
    """A user who shares a song, plus a second user who can rate it."""
    with app.app_context():
        sharer = User(username="sharer", email="sharer@example.com")
        rater = User(username="rater", email="rater@example.com")
        db.session.add_all([sharer, rater])
        db.session.flush()

        song = Song(title="Midnight Drive", artist="The Wanderers", shared_by=sharer.id)
        db.session.add(song)
        db.session.commit()
        yield {"sharer": sharer, "rater": rater, "song": song}


def test_rating_a_song_notifies_the_sharer(app, sharer_and_song):
    """
    Regression test for Issue #4.

    When one user rates another user's shared song, the song's original sharer
    should receive a 'song_rated' notification. Against the buggy version of
    rate_song (which only persisted the Rating and never called
    create_notification), no notification exists and this test fails.
    """
    with app.app_context():
        sharer = sharer_and_song["sharer"]
        rater = sharer_and_song["rater"]
        song = sharer_and_song["song"]

        rate_song(rater.id, song.id, 5)

        notifs = (
            db.session.query(Notification)
            .filter_by(user_id=sharer.id, notification_type="song_rated")
            .all()
        )
        assert len(notifs) == 1
        assert song.title in notifs[0].body


def test_rating_your_own_song_does_not_notify(app, sharer_and_song):
    """
    A user rating their own song should not generate a notification to themselves
    (the guard that prevents self-notifications).
    """
    with app.app_context():
        sharer = sharer_and_song["sharer"]
        song = sharer_and_song["song"]

        rate_song(sharer.id, song.id, 4)

        notifs = (
            db.session.query(Notification)
            .filter_by(user_id=sharer.id, notification_type="song_rated")
            .all()
        )
        assert notifs == []
