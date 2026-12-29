"""Nobody gets into somebody else's private things, whatever address they try.

One person has private maps, setups, drafts, games, messages, orders and cases.
A word that is written nowhere else marks all of it. Then a visitor and another
player ask for every address the site has, with those IDs in the address, in
the query and in the form. The word must never come back, nothing that belongs
to the person may change, and no address may answer with an error page. A
player in the same game tries as well, and may see the game but nothing else.

A new address is tried by itself. One with a new kind of ID in it makes the
test fail until the ID is added to ``choices``.
"""
from collections import Counter
from datetime import timedelta
import gzip
import io
import itertools
import json
import tempfile
import uuid

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import override_settings
from django.urls import NoReverseMatch, URLPattern, get_resolver, reverse
from django.utils import timezone

from .gameplay import phase_key
from .management.commands.create_local_player import EXAMPLE
from .map_package import create_map, create_setups, read_package
from .models import (ChatConversation, ChatMembership, ChatMessage, FriendshipRequest, GeometryRepairDraft, HelpVideo, MapImportDraft,
                     MapJob, MapTemplate, ModerationAction, ModerationReport, Party, PartyChatState, PartyDraft, PartyInvitation,
                     PartyOrder, PartyParticipant, PhaseRecord, Profile, ReportEvidence, ReportNote, StartSetup, SupportCase, SupportReply)
from .notification_models import Notification
from .practice import start_practice
from .setup_service import export_setup
from .test_game_service import create_test_game
from .testing_helpers import NorwegianClient, NorwegianTestCase as TestCase

SECRET = "xqzsecret"  # what only its owner may see
GAME = "xqzgame"      # what only the players of a game may see
OUTSIDE = {"admin"}   # Django's own administration has its own tests


def addresses():
    """(name, the IDs in the address) for every page the site answers to."""
    found = {}

    def walk(patterns, before=()):
        for pattern in patterns:
            keys = (*before, *getattr(pattern.pattern, "converters", {}))
            if not keys and hasattr(pattern.pattern, "regex"):
                keys = tuple(pattern.pattern.regex.groupindex)
            if isinstance(pattern, URLPattern):
                found.setdefault(pattern.name, keys)
            elif getattr(pattern, "namespace", None) not in OUTSIDE:
                walk(pattern.url_patterns, keys)
    walk(get_resolver().url_patterns)
    return found


def picture():
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo
    note, out = PngInfo(), io.BytesIO()
    note.add_text("Comment", SECRET)
    Image.new("RGB", (40, 30), "white").save(out, "PNG", pnginfo=note)
    return out.getvalue()


def rows_of_everything():
    """Every row in the database as (model, key) -> its values."""
    found = {}
    for model in apps.get_models():
        if model._meta.app_label in {"home", "auth"} and model.__name__ not in {"AccountRateLimit", "DailyPageViews", "Permission", "StoredMapLayout", "CatalogPreview"}:
            for row in model.objects.values():
                found[model.__name__, str(row[model._meta.pk.attname])] = row
    return found


class PrivateAddresses:
    @classmethod
    def setUpClass(cls):
        media = tempfile.TemporaryDirectory()
        cls.addClassCleanup(media.cleanup)
        cls.enterClassContext(override_settings(MEDIA_ROOT=media.name, ENFORCE_WRITE_LIMITS=False))
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        now = timezone.now()
        make = get_user_model().objects.create_user
        cls.owner, cls.friend = make("map-owner", email=f"{SECRET}@example.org"), make("friend-of-owner")
        cls.rival, cls.stranger, cls.admin = make("rival"), make("stranger"), make("site-admin", is_staff=True, is_superuser=True)
        Profile.objects.create(user=cls.owner, display_name="Owner")
        package = read_package(EXAMPLE.read_bytes())

        def content(person, name):
            board, approved = create_map(person, {**package, "name": name})
            assert approved
            return board, create_setups(person, board, package)[0][0]

        def spoil(board, setup, word):
            """What the owner changed after the version other people see."""
            for row in (board, setup):
                row.name, row.description = f"{word} name", f"{word} text"
            board.map_data["regions"][0]["name"] = f"{word} region"
            setup.map_rules["regions"][0]["name"] = f"{word} region"
            setup.setup_data["nations"][0]["name"] = f"{word} country"
            board.save(), setup.save()

        cls.map, cls.setup = content(cls.owner, "To be hidden")
        spoil(cls.map, cls.setup, SECRET)
        cls.map.source_image.save("helper.png", ContentFile(picture()))
        cls.public_map, cls.public_setup = content(cls.owner, "Open map")
        browser = NorwegianClient()
        browser.force_login(cls.owner)
        browser.post(reverse("map_share", args=[cls.public_map.pk]), {"shared": "yes"})
        browser.post(reverse("setup_share", args=[cls.public_setup.pk]), {"shared": "yes", "confirm_map_share": "yes"})
        cls.public_map.refresh_from_db(), cls.public_setup.refresh_from_db()
        assert cls.public_map.is_shared and cls.public_setup.is_shared
        spoil(cls.public_map, cls.public_setup, SECRET)
        cls.own_map, cls.own_setup = content(cls.stranger, "The stranger's own map")

        cls.import_draft = MapImportDraft.objects.create(map_template=cls.map, preview_data={"width": 40, "height": 30, "regions": [], "note": SECRET})
        cls.import_draft.source_image.save("draft.png", ContentFile(picture()))
        cls.geometry_draft = GeometryRepairDraft.objects.create(map_template=cls.map, base_fingerprint="x", preview_data={
            "map_data": cls.map.map_data, "geometry": cls.map.geometry_data, "candidates": [], "report": {"note": SECRET}})
        cls.job = MapJob.objects.create(owner=cls.owner, map_template=cls.map, kind="geometry_preview", status="failed", base_fingerprint="x",
                                        error_code="failed", error_detail=SECRET, expires_at=now + timedelta(days=1))
        cls.party_draft = PartyDraft.objects.create(owner=cls.owner, map_template=cls.map, setup=cls.setup, step=4,
                                                    settings_data={"name": f"{SECRET} draft", "description": SECRET})

        clean = cls.own_setup.map_rules
        board = json.loads(json.dumps(clean))
        board["regions"][0]["name"] = f"{GAME} region"
        countries = [row["id"] for row in cls.own_setup.setup_data["nations"]]
        from .engine_runtime import initialize_position
        rules = export_setup(cls.own_setup.setup_data, clean, setup_id="private-addresses")
        position = initialize_position(clean, rules)

        def game(title, status, players, **values):
            party = Party.objects.create(**{
                "owner": cls.owner, "name": f"{GAME} {title}", "description": f"{GAME} text", "map_name": "Map", "setup_name": "Setup",
                "map_snapshot": board, "geometry_snapshot": cls.own_setup.map_geometry, "setup_snapshot": cls.own_setup.setup_data,
                "setup_rules": rules, "registration_deadline": now + timedelta(days=2), "victory_sc": 12, "status": status,
                "position_data": position if status != "waiting" else {}, "territories": {}, "phase_deadline": now + timedelta(days=2) if status == "running" else None,
                "started_at": now if status != "waiting" else None, **values})
            seats = [PartyParticipant.objects.create(party=party, user=user, nation=nation) for user, nation in zip(players, countries)]
            PartyChatState.objects.get_or_create(party=party)
            return party, seats
        people = [cls.owner, cls.friend, cls.rival]
        # The name of a password game is on the page that asks for the password.
        cls.waiting, _ = game("password", "waiting", people[:2], access="password", password_hash="!", name="Password game", description="")
        cls.running, seats = game("running", "running", people)
        cls.finished, _ = game("finished", "finished", people[:2], result={"winners": [countries[0]], "condition": "sc"})
        PhaseRecord.objects.create(party=cls.running, phase_key="earlier", before=position, after=position, orders=[])
        own_places = [place for place, unit in position["units"].items() if unit["nation"] == countries[0]]
        PartyOrder.objects.create(party=cls.running, phase_key=phase_key(cls.running), province=own_places[0].split("/")[0], nation=countries[0],
                                  order={"kind": "hold", "from": own_places[0], "note": SECRET}, submitted_by=cls.owner)
        cls.common = ChatConversation.objects.create(party=cls.running, kind="common")
        cls.room = ChatConversation.objects.create(party=cls.running, kind="private", private_key=f"{cls.owner.pk}:{cls.friend.pk}")
        for room, members, word in ((cls.common, seats, GAME), (cls.room, seats[:2], SECRET)):
            for seat in members:
                ChatMembership.objects.create(conversation=room, user=seat.user, participant_id=seat.pk)
            cls.message = ChatMessage.objects.create(conversation=room, sender=cls.owner, sender_nation=countries[0], text=f"{word} plan", client_id=uuid.uuid4())
        cls.practice = start_practice(cls.owner, cls.setup, "", "easy")
        cls.test_party = create_test_game(cls.admin, cls.setup, name=f"{SECRET} test")
        cls.own_party, _ = game("own", "waiting", [cls.stranger], owner=cls.stranger, name="The stranger's own game", description="", map_snapshot=clean)

        cls.case = SupportCase.objects.create(user=cls.owner, subject=f"{SECRET} subject", category="other", message=SECRET, deduplication_key="x",
                                              contact_email=f"{SECRET}@example.org")
        SupportReply.objects.create(case=cls.case, author=cls.admin, body=f"{SECRET} reply")
        cls.report = ModerationReport.objects.create(reporter=cls.owner, reported_user=cls.stranger, target_kind="user", target_id=str(cls.stranger.pk),
                                                     target_label=SECRET, category="other", description=f"{SECRET} report", fingerprint="x")
        ReportEvidence.objects.create(report=cls.report, snapshot={"note": SECRET})
        ReportNote.objects.create(report=cls.report, author=cls.admin, text=SECRET)
        cls.action = ModerationAction.objects.create(actor=cls.admin, user=cls.owner, kind="warning", reason=f"{SECRET} reason")
        cls.video = HelpVideo.objects.create(title=f"{SECRET} video", external_url="https://www.youtube.com/watch?v=rys_foiNC1Q")
        cls.invitation = PartyInvitation.objects.create(party=cls.waiting, sender=cls.owner, recipient=cls.friend)
        cls.friendship = FriendshipRequest.objects.create(pair_key="x", sender=cls.owner, recipient=cls.friend)
        Notification.objects.create(user=cls.owner, kind="phase", key="x", party=cls.running, data={"text": SECRET})
        cls.countries = countries

    def choices(self):
        parties = [self.waiting, self.running, self.finished, self.practice, self.test_party, self.own_party]
        maps, setups = [self.map, self.public_map, self.own_map], [self.setup, self.public_setup, self.own_setup]
        targets = [*(("map", row) for row in maps[:2]), *(("setup", row) for row in setups[:2]), *(("party", row) for row in parties[:3]),
                   ("user", self.owner), ("message", self.message)]
        ids = lambda rows: [row.pk for row in rows]
        return {
            ("party_id",): [(pk,) for pk in ids(parties)], ("map_id",): [(pk,) for pk in ids(maps)], ("setup_id",): [(pk,) for pk in ids(setups)],
            ("conversation_id",): [(pk,) for pk in ids([self.common, self.room])], ("message_id",): [(self.message.pk,)],
            ("draft_id",): [(pk,) for pk in ids([self.import_draft, self.geometry_draft, self.party_draft])], ("job_id",): [(self.job.pk,)],
            ("kind", "target_id"): [(kind, row.pk) for kind, row in targets], ("case_id",): [(pk,) for pk in ids([self.case, self.report])],
            ("user_id",): [(self.owner.pk,)], ("video_id",): [(self.video.pk,)], ("invitation_id",): [(self.invitation.pk,)], ("action_id",): [(self.action.pk,)],
            ("art_id",): [(1,)], ("digest",): [("0" * 32,)], ("version_id",): [("1",)], ("path",): [(self.map.source_image.name,), (self.import_draft.source_image.name,)],
            ("fingerprint", "language"): [("0" * 32, "nb")], ("token",): [("guess",)], ("uidb64", "token"): [("MQ", "guess")],
            ("purpose", "code"): [("link", "guess"), ("login", "guess")], ("slug",): [("convoy",)],
            ("action",): [(value,) for value in ("extend", "advance", "remove", "cancel", "phase", "victory", "surrender")]}

    def filled(self, keys):
        """Every way to fill in the IDs of an address."""
        choices, parts, left = self.choices(), [], list(keys)
        while left:
            size = next((size for size in (2, 1) if tuple(left[:size]) in choices), None)
            self.assertIsNotNone(size, f"add the ID {left[0]!r} to choices()")
            names, left = tuple(left[:size]), left[size:]
            parts.append([dict(zip(names, values)) for values in choices[names]])
        return [{key: value for part in row for key, value in part.items()} for row in itertools.product(*parts)]

    def bodies(self, name):
        """The person's IDs wherever a form or a query could take one."""
        everything = {"setup": self.setup.pk, "setup_id": self.setup.pk, "map": self.map.pk, "map_id": self.map.pk, "map_template": self.map.pk, "start_setup": self.setup.pk,
                      "draft": self.party_draft.pk, "party_draft": self.party_draft.pk, "party": self.running.pk, "party_id": self.running.pk, "source_party": self.running.pk,
                      "user": self.owner.pk, "user_id": self.owner.pk, "recipient": self.owner.pk, "request_id": self.friendship.pk, "participant": self.running.participants.first().pk,
                      "case": self.case.pk, "record": self.running.phase_history.first().pk, "nation": self.countries[0], "nation_id": self.countries[0], "province": "x",
                      "name": "Taken over", "title": "Taken over", "description": "Taken over", "message": "Taken over", "reason": "Taken over", "subject": "Taken over", "category": "other",
                      "password": "guess", "confirm": "yes", "confirmed": "yes", "confirm_map_share": "yes", "shared": "yes", "level": "easy", "phase_key": phase_key(self.running),
                      "revision": 1, "map_revision": 1, "message_id": self.message.pk, "creator": "map-owner", "status": "all", "view": "orders", "format": "state"}
        actions = {"contact_action": ("accept", "decline", "remove", "invite"), "practice_home": ("start",), "practice_game": ("round", "restart", "remove", "delete"),
                   "party_play": ("save", "delete", "battles-decide"), "map_remove": ("delete", "archive"), "setup_remove": ("delete", "archive"), "setup_create": ("select", "complete"),
                   "party_wizard": ("create", "next"), "invitation_action": ("open", "decline"), "party_join": ("unlock", "join"), "party_adapt": ("confirm",)}
        as_json = {"play_action": [{"action": action, "order": {"kind": "hold", "from": "x"}, "province": "x", "ready": True, "nation": self.countries[0]} for action in ("save", "delete", "ready", "start_units", "battles")],
                   "party_chat_action": [{"action": action, "conversation_id": str(room.pk), "text": "Taken over", "client_id": str(uuid.uuid4()), "user_ids": ["p1"], "user_id": "p1", "name": "Taken over",
                                          "message_id": self.message.pk} for room in (self.common, self.room) for action in ("send", "read", "leave", "rename", "add", "remove", "grant_admin", "create")],
                   "wizard_save": [{"map_data": {}, "revision": 1}], "map_connections": [{"action": "recompute"}], "map_complete": [{"revision": 1}], "setup_save": [{"setup_data": {}, "revision": 1}],
                   "catalog_reaction": [{"action": "like", "value": "yes"}]}
        as_json["practice_action"] = as_json["test_play_action"] = as_json["play_action"]
        for body in as_json.get(name, ()):
            yield json.dumps({"phase_key": everything["phase_key"], "format": "state", **body}), "application/json"
        for action in actions.get(name, ("save",)):
            yield {**everything, "action": action}, None

    def text_of(self, response):
        raw = b"".join(response.streaming_content) if response.streaming else response.content
        if response.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        return (raw.decode("utf-8", "replace") + " " + " ".join(f"{key}: {value}" for key, value in response.items())).lower()

    def try_everything(self, person, hidden, only=None):
        """Ask for every address as ``person``: what came back, and what became different in the database."""
        client = NorwegianClient(raise_request_exception=False)
        if person is not None:
            client.force_login(person)
        own = {row.pk for row in (self.own_map, self.own_setup, self.own_party)}
        before, leaks, broken, answers = rows_of_everything(), [], [], Counter()
        query = next(body for body, kind in self.bodies("") if kind is None)
        for name, keys in sorted(addresses().items()):
            if name in {"logout", "set_language", "party_surrender"} or only and only not in keys:
                continue
            bodies, tried = list(self.bodies(name)), 0
            for values in self.filled(keys):
                if values and set(values.values()) <= own:
                    continue  # nothing of anybody else in it
                try:
                    address = reverse(name, kwargs=values)
                except NoReverseMatch:
                    continue  # a kind of ID this address does not take
                requests = [("get", {})] + ([] if tried else [("get", {"data": query})])
                requests += [("post", {"data": body, **({"content_type": kind} if kind else {})}) for body, kind in bodies]
                for method, options in requests:
                    response = getattr(client, method)(address, **options)
                    answers[response.status_code] += 1
                    if response.status_code == 500:
                        broken.append((method, name, values))
                    text = self.text_of(response)
                    leaks += [(word, method, name, values, response.status_code) for word in hidden if word in text]
                tried += 1
            self.assertTrue(tried, f"{name} was never tried")
        after = rows_of_everything()
        changed = {key: {field for field in row if after[key][field] != row[field]} if key in after else {"gone"}
                   for key, row in before.items() if after.get(key) != row}
        new = {key: after[key] for key in after.keys() - before.keys()}
        # A copy of an open map must be a copy of what is open.
        leaks += [(word, "saved in", *key) for key, row in new.items() for word in hidden if word in json.dumps(row, default=str).lower()]
        self.assertEqual(leaks, [])
        self.assertEqual(broken, [])
        self.assertGreater(answers[200], 5)  # some pages did open, so the words were looked for
        theirs = {key: fields for key, fields in changed.items() if person is None or person.pk not in {
            before[key].get("owner_id"), before[key].get("user_id"), before[key].get("id") if key[0] == "User" else None}}
        return theirs, new

    def others_games(self):
        return {row.pk for row in (self.waiting, self.running, self.finished, self.practice, self.test_party)}


class VisitorAndRivalTests(PrivateAddresses, TestCase):
    def test_a_visitor_sees_and_changes_nothing(self):
        changed, new = self.try_everything(None, (SECRET, GAME))
        self.assertEqual((changed, new), ({}, {}))

    def test_a_player_in_the_same_game_sees_the_game_and_nothing_else(self):
        changed, new = self.try_everything(self.rival, (SECRET,), only="party_id")
        # Only what the rival may do: play their own country (which locks the game's row), and write in the common conversation.
        self.assertEqual(changed, {("Party", str(self.running.pk)): {"admission_revision", "updated_at"},
                                   ("PartyChatState", str(self.running.chat_state.pk)): {"revision"}, ("ChatConversation", str(self.common.pk)): {"updated_at"}})
        said = [row for (model, _pk), row in new.items() if model == "ChatMessage"]
        self.assertEqual([(row["conversation_id"], row["sender_id"]) for row in said], [(self.common.pk, self.rival.pk)])
        self.assertFalse([key for key, row in new.items() if key[0] in {"PartyOrder", "PartyParticipant", "ChatMembership", "PhaseRecord"}])
        client = NorwegianClient()
        client.force_login(self.rival)
        self.assertContains(client.get(reverse("party_play", args=[self.running.pk])), f"{GAME} running")


class StrangerTests(PrivateAddresses, TestCase):
    def test_another_player_sees_and_changes_nothing(self):
        changed, new = self.try_everything(self.stranger, (SECRET, GAME))
        self.assertEqual(changed, {})
        self.assertFalse([key for key, row in new.items() if row.get("party_id") in self.others_games()])
        # The check itself works: what is open could be copied.
        copies = [row["name"] for (model, _pk), row in new.items() if model == "MapTemplate"]
        self.assertIn("Open map – kopi", copies)
