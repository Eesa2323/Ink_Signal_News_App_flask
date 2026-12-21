import pytest

from app import create_app, db
from app.models import Bookmark, Comment, Notification, Post, User


# Fixture that spins up the app with a throwaway SQLite database so tests
# don't touch the real one. Cleans up everything when the test is done.
@pytest.fixture
def client(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-key",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'test.sqlite3'}",
        }
    )
    with app.test_client() as client:
        yield client
    with app.app_context():
        db.drop_all()


def signup(client, username, email):
    return client.post(
        "/auth/signup",
        data={"username": username, "email": email, "password": "password"},
        follow_redirects=True,
    )


def login(client, identifier):
    return client.post(
        "/auth/login",
        data={"identifier": identifier, "password": "password"},
        follow_redirects=True,
    )


def test_blog_crud_and_notifications(client):
    # Writer signs up and creates a post.
    signup(client, "writer", "writer@example.com")
    response = client.post(
        "/post/new",
        data={"title": "First note", "body": "A thought worth sharing."},
        follow_redirects=True,
    )
    assert b"First note" in response.data

    with client.application.app_context():
        post = Post.query.one()
        post_id = post.id

    # Writer logs out, reader signs up, likes the post and leaves a comment.
    client.post("/auth/logout")
    signup(client, "reader", "reader@example.com")
    client.post(f"/post/{post_id}/like", follow_redirects=True)
    client.post(f"/post/{post_id}/comment", data={"body": "This stayed with me."})

    with client.application.app_context():
        assert Notification.query.count() == 2

    # Writer logs back in and checks their notifications inbox.
    client.post("/auth/logout")
    login(client, "writer")
    inbox = client.get("/notifications")
    assert b"reader liked your post" in inbox.data
    assert b"reader commented on your post" in inbox.data

    # Writer edits their own post, then deletes it.
    edited = client.post(
        f"/post/{post_id}/edit",
        data={"title": "Updated note", "body": "Updated body."},
        follow_redirects=True,
    )
    assert b"Updated note" in edited.data

    deleted = client.post(f"/post/{post_id}/delete", follow_redirects=True)
    assert b"Post deleted" in deleted.data
    with client.application.app_context():
        assert Post.query.count() == 0


def test_post_reading_time_is_at_least_one_minute(client):
    with client.application.app_context():
        # The estimate rounds up at 200 words per minute.
        assert Post(title="Short", body="Just a few words.").reading_time_minutes == 1
        assert Post(title="Long", body="word " * 201).reading_time_minutes == 2


def test_post_detail_offers_copy_link(client):
    # A published story page exposes its absolute URL to the copy-link button.
    signup(client, "writer", "writer@example.com")
    client.post(
        "/post/new",
        data={"title": "Shareable note", "body": "A story to share."},
    )

    response = client.get("/post/1")

    assert b"Copy link" in response.data
    assert b'data-share-url="http://localhost/post/1"' in response.data


def test_users_can_delete_only_their_own_comments(client):
    # Create one post and a comment by its author.
    signup(client, "writer", "writer@example.com")
    client.post(
        "/post/new",
        data={"title": "Conversation", "body": "A story to discuss."},
    )
    client.post("/post/1/comment", data={"body": "Writer's comment."})

    # A different user cannot remove the writer's comment, but can remove their own.
    client.post("/auth/logout")
    signup(client, "reader", "reader@example.com")
    denied = client.post("/comment/1/delete", follow_redirects=True)
    assert b"You can only delete your own comments." in denied.data
    client.post("/post/1/comment", data={"body": "Reader's comment."})

    with client.application.app_context():
        reader_comment_id = Comment.query.filter_by(body="Reader's comment.").one().id

    deleted = client.post(
        f"/comment/{reader_comment_id}/delete",
        follow_redirects=True,
    )
    assert b"Comment deleted." in deleted.data

    with client.application.app_context():
        assert [comment.body for comment in Comment.query.all()] == ["Writer's comment."]


def test_home_page_search_matches_title_and_body(client):
    # Create separate stories to confirm both searchable fields are included.
    signup(client, "writer", "writer@example.com")
    client.post(
        "/post/new",
        data={"title": "Quiet mornings", "body": "A journal entry."},
    )
    client.post(
        "/post/new",
        data={"title": "City walks", "body": "Finding quiet in the city."},
    )

    title_match = client.get("/?q=mornings")
    body_match = client.get("/?q=quiet")
    no_match = client.get("/?q=nonexistent")

    assert b"Quiet mornings" in title_match.data
    assert b"City walks" not in title_match.data
    assert b"City walks" in body_match.data
    assert b"No stories found." in no_match.data


def test_author_profile_lists_only_the_authors_stories(client):
    # Publish stories as two users and check the profile only lists its owner.
    signup(client, "writer", "writer@example.com")
    client.post(
        "/post/new",
        data={"title": "Writer story", "body": "A story from the writer."},
    )
    with client.application.app_context():
        author_id = User.query.filter_by(username="writer").one().id

    client.post("/auth/logout")
    signup(client, "reader", "reader@example.com")
    client.post(
        "/post/new",
        data={"title": "Reader story", "body": "A story from the reader."},
    )

    profile = client.get(f"/author/{author_id}")

    assert b"Writer story" in profile.data
    assert b"Reader story" not in profile.data


def test_bookmarks_are_private_and_can_be_removed(client):
    # Publish a story as one user, then save it from another account.
    signup(client, "writer", "writer@example.com")
    client.post(
        "/post/new",
        data={"title": "Worth keeping", "body": "A story to revisit."},
    )
    client.post("/auth/logout")
    signup(client, "reader", "reader@example.com")

    saved = client.post("/post/1/bookmark", follow_redirects=True)
    assert b"Remove bookmark" in saved.data
    reading_list = client.get("/bookmarks")
    assert b"Worth keeping" in reading_list.data

    # Another account has its own empty reading list.
    client.post("/auth/logout")
    signup(client, "other", "other@example.com")
    assert b"Worth keeping" not in client.get("/bookmarks").data

    # The original reader can toggle the bookmark off again.
    client.post("/auth/logout")
    login(client, "reader")
    removed = client.post("/post/1/bookmark", follow_redirects=True)
    assert b"Save for later" in removed.data
    with client.application.app_context():
        assert Bookmark.query.count() == 0


def test_users_can_edit_only_their_own_comments_and_not_blank_them(client):
    # Create a post with a comment, then verify edit ownership and validation.
    signup(client, "writer", "writer@example.com")
    client.post(
        "/post/new",
        data={"title": "Conversation", "body": "A story to discuss."},
    )
    client.post("/post/1/comment", data={"body": "Original comment."})
    client.post("/auth/logout")
    signup(client, "reader", "reader@example.com")

    denied = client.post(
        "/comment/1/edit",
        data={"body": "Changed by another user."},
        follow_redirects=True,
    )
    assert b"You can only edit your own comments." in denied.data

    client.post("/post/1/comment", data={"body": "Reader comment."})
    with client.application.app_context():
        reader_comment_id = Comment.query.filter_by(body="Reader comment.").one().id

    edited = client.post(
        f"/comment/{reader_comment_id}/edit",
        data={"body": "Updated reader comment."},
        follow_redirects=True,
    )
    assert b"Comment updated." in edited.data
    assert b"Updated reader comment." in edited.data

    blank = client.post(
        f"/comment/{reader_comment_id}/edit",
        data={"body": "   "},
        follow_redirects=True,
    )
    assert b"A comment cannot be empty." in blank.data
    with client.application.app_context():
        assert Comment.query.filter_by(id=reader_comment_id).one().body == "Updated reader comment."
