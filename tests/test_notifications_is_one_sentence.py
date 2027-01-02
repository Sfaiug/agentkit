"""The real menu, with both a saved bot and a webhook on loopback."""

import json
import re
from socketserver import ThreadingTCPServer
import sys, threading
import unittest

from fixtures.akbin import AK, Home, REAL_TMUX, REPO
from fixtures.akterm import Terminal
from fixtures.sink import Sink
import test_a_card_goes_where_its_owner_chose as cards
from test_a_telegram_bot_is_connected_by_two_calls import TOKEN, Telegram, message, ok
from test_key_one_highlight import click, point

AK_AT = """import runpy, ssl, sys, types; sys.path[:0] = [{!r}]; from agentkit import channels
channels.TELEGRAM_API = channels.MAIL_DIRECTORY = channels.MAIL_EXCHANGERS = {!r}
channels.MAIL_PORTS = (({!r}, "STARTTLS"),)
ssl.create_default_context = lambda: types.SimpleNamespace(wrap_socket=lambda sock, **_kw: sock)
sys.argv = ["ak"]; runpy.run_path({!r}, run_name="__main__")"""


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class Notifications(unittest.TestCase):
    def test_preview_choice_marks_and_sample(self):
        with Home() as home, Sink(home) as sink:
            login = {"chat": 77, "token": "123:acme"}
            path = home.write(".agentkit/secrets/notify.json", {"on": "telegram", "telegram": login})
            home.write(".agentkit/secrets/discord_webhook", sink.url)
            term = Terminal(home, size=(100, 16), env={"NO_COLOR": "1"})
            term.open("Notifications")
            first = term.wait("⏎ connect")
            self.assertIn("␣ choose", first)
            self.assertIn("🙋 Needs you · checkout-speed", first)
            self.assertIn("■ needs me ■ is done", " ".join(first.split()))
            term.keys("Right", "Space", "Right", "Space")
            away = term.wait("1  Type the address to send to")
            for word in ("Tell me on", "Phone push", "when a session", "esc back"):
                self.assertEqual(first.split(word)[0].count("\n"), away.split(word)[0].count("\n"))
            self.assertEqual(json.loads(path.read_text())["on"], "telegram")
            term.keys("Right", "Space", "Down", "Left", "Space")
            term.wait("✅ Done · checkout-speed")
            term.keys("Right", "Space")
            self.assertNotIn("send me one now", term.wait("No notifications selected"))
            self.assertEqual(json.loads(path.read_text()), {
                "on": "discord", "telegram": login, "needs": False, "done": False})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            term.resize(100, 10)            # where the card does not fit under the marks
            term.wait(lambda s: "when a session" in s and "esc back" in s
                      and "No notifications selected" not in s)
            term.keys("Down")
            term.wait("› │ No notifications selected")      # lit itself, so no mark out of view is
            term.keys("Enter", "Space")     # nothing to press
            term.resize(100, 16)
            self.assertIn("□  needs me  □  is done", term.wait("□  is done"))
            self.assertEqual(sink.pages(), [])
            term.keys("Up", "Right", "Space")
            term.wait("✅ Done · checkout-speed")
            term.keys("Down", "Enter")
            term.wait("✓ sent")
            self.assertEqual(sink.pages(), ["✅ Done · checkout-speed"])
            for height in (16, 12):     # with and without room for the whole card
                term.resize(100, height)
                term.wait("⏎ send")
                sink.script(403)
                with sink._lock:     # the refusal lands after the waiting page is drawn
                    term.keys("Enter")
                    term.wait(lambda s: "esc back" in s and "⏎ send" not in s)
                refused = term.wait("Could not send the message (HTTP 403).")
                self.assertTrue(refused.startswith("agentkit · config · notifications"), refused)

    def test_the_pointer_alone_brings_nothing_under_the_places(self):
        with Home() as home, Sink(home):
            login = {"chat": 77, "token": "123:acme"}
            path = home.write(".agentkit/secrets/notify.json", {"on": "telegram", "telegram": login})
            term = Terminal(home, size=(50, 24), env={"NO_COLOR": "1"})
            term.open("Notifications")
            shown = term.wait("│ Telegram").splitlines()
            row = next(n for n, line in enumerate(shown, 1) if "[●] Telegram" in line)
            at = shown[row - 1].index("Email") + 1
            term.type(point(at, row))
            pointed = term.wait(lambda s: "⏎ connect" in s and "␣ choose" not in s)
            self.assertIn("│ Telegram", pointed)
            term.type(point(1, 1) + click(at, row))     # pressed, its steps come, and nothing else
            self.assertNotIn("│ Telegram", term.wait("1  Type the address to send to"))
            self.assertEqual(json.loads(path.read_text())["on"], "telegram")
            # below the places is what the one in use has, its button a key away
            term.keys("Down", "Down")
            term.wait("│ Telegram")
            term.keys("Down")
            term.wait("⏎ send")
            term.keys("Enter")
            term.wait("✓ sent")
            term.type(point(at, row))       # nor does it take away what was said
            self.assertIn("✓ sent", term.wait("⏎ connect"))
            term.keys("Left", "Left", "Enter")   # its steps, left for another place, are not up again
            term.wait("open @BotFather")
            term.keys("Down")
            term.wait("Paste its link")
            term.keys("Down")
            self.assertIn("│ Telegram", term.wait("␣ mark"))
            term.keys("Up", "Up", "Enter")          # nor left for the marks, the pointer between
            shown = term.wait("open @BotFather").splitlines()
            row = next(n for n, line in enumerate(shown, 1) if "Discord" in line)
            term.type(point(shown[row - 1].index("Discord") + 1, row))
            term.wait("[○] Discord")
            term.keys("Down")
            self.assertIn("│ Telegram", term.wait("␣ mark"))
            # a key line of two lines for the place pointed at takes no line from the page
            term.keys("Up", "Up")
            term.resize(40, 18)
            term.keys("Down", "Down", "Down")
            shown = term.wait(lambda s: "[■] is done" in s and "send me one now" in s).splitlines()
            row = next(n for n, line in enumerate(shown, 1) if "Telegram" in line)
            term.type(point(shown[row - 1].index("Telegram") + 1, row))
            self.assertIn("send me one now", term.wait("␣ choose"))

    def test_steps_pressed_from_another_place_are_all_shown_before_they_connect(self):
        with Home() as home, Sink(home) as sink:
            term = Terminal(home, size=(100, 12), env={"NO_COLOR": "1"})
            term.open("Notifications")
            term.keys("Left", "Left")
            shown = term.wait("1  Install the app").splitlines()
            at, row = next((line.index("Email") + 1, n) for n, line in enumerate(shown, 1) if "Email" in line)
            step = next(n for n, line in enumerate(shown, 1) if "1  Install" in line)
            term.type(point(at, row))
            term.wait("⏎ connect")
            term.type(click(8, step))
            term.wait("Subscribe in it to")
            self.assertFalse((home.path / ".agentkit/secrets/notify.json").exists())
            self.assertEqual(sink.pages(), [])

    def test_a_phone_is_connected_by_its_steps_and_gets_a_first_message(self):
        with Home() as home, Sink(home) as sink:
            term = Terminal(home, size=(100, 16), env={"NO_COLOR": "1"})
            term.open("Notifications")
            self.assertNotIn("●", term.wait("Paste its link"))      # none is connected yet
            term.keys("Left", "Left")       # from Discord, where cards go until one is connected
            topic = re.search(r"  1  Install the app ntfy on your phone\n\n  2  Subscribe in it to "
                              r"(ak(-\w{4}){3})\n\n  3  Press", term.wait("Enter for a first"))[1]
            path = home.path / ".agentkit/secrets/notify.json"
            self.assertFalse(path.exists())
            term.type("\033[<0;9;7M\033[<0;9;7m")       # a click on its first step
            term.wait(lambda s: "✓ sent" in s and "│ Phone push" in s)
            self.assertEqual(json.loads(path.read_text()), {
                "on": "push", "push": {"topic": topic}, "needs": True, "done": True})
            self.assertEqual(sink.pages(), ["🙋 Needs you · checkout-speed"])
            term.keys("Up", "Up", "Enter")      # its steps again, for a second phone
            term.wait(f"  2  Subscribe in it to {topic}\n")
            term.keys("Escape")     # its message again
            term.wait("│ Phone push")

    def test_an_arrow_goes_to_the_place_it_points_at(self):
        with Home() as home:
            term = Terminal(home, size=(40, 24), env={"NO_COLOR": "1"})
            term.open("Notifications")
            for keys, lit in (("Up", "] Telegram"), ("Down", "] Discord"),      # from under it
                              ("Down Down", "] is done")):
                term.keys(*keys.split())
                term.wait(lit)
            term.type("\x1b[<64;7;7M" * 2)      # one swipe, as ↑ twice
            term.wait("] Discord")

    def test_a_short_screen_shows_every_step_before_enter_connects(self):
        for size, to_phone in (((100, 12), ("Left", "Left")), ((40, 12), ("Up", "Right"))):
            with self.subTest(size=size), Home() as home, Sink(home) as sink:
                term = Terminal(home, size=size, env={"NO_COLOR": "1"})
                term.open("Notifications")
                term.keys(*to_phone)
                topic, seen = None, term.wait("[○] Phone push")
                path = home.path / ".agentkit/secrets/notify.json"
                while "⏎ next" in seen:
                    self.assertFalse(path.exists())
                    before = seen
                    term.keys("Enter")
                    seen = term.wait(lambda s: "esc back" in s and s != before)
                    topic = re.search(r"ak(-\w{4}){3}", before + seen) or topic
                self.assertIn("message", seen)
                term.keys("Enter")
                term.wait("✓ sent")
                self.assertEqual(json.loads(path.read_text())["push"], {"topic": topic[0]})
                self.assertEqual(sink.pages(), ["🙋 Needs you · checkout-speed"])

    def test_a_phone_connected_in_another_window_stays(self):
        with Home() as home, Sink(home) as sink:
            term = Terminal(home, size=(100, 14), env={"NO_COLOR": "1"})
            term.open("Notifications")
            term.keys("Left", "Left")
            term.wait("[○] Phone push")
            other = {"on": "discord", "push": {"topic": "ak-7f3k-q2mv-x4hd"}}
            path = home.write(".agentkit/secrets/notify.json", other)
            # drawn again since, the steps are still this page's, and Space chooses no other phone
            term.keys("Space", "Enter")
            term.wait("Enter for a first")
            term.keys("Enter")
            term.wait("Already connected in another window.")
            self.assertEqual(json.loads(path.read_text()), other)
            self.assertEqual(sink.pages(), [])

    def test_a_press_chooses_only_what_the_page_showed_connected(self):
        bot = {"on": "telegram", "telegram": {"chat": 77, "token": "123:acme"}}
        topic = "ak-7f3k-q2mv-x4hd"
        for press in ("Space", "click"):
            with self.subTest(press=press), Home() as home, Sink(home):
                path = home.write(".agentkit/secrets/notify.json", bot)
                term = Terminal(home, size=(100, 24), env={"NO_COLOR": "1"})
                term.open("Notifications")
                shown = term.wait("│ Telegram").splitlines()
                at, row = next((line.index("Phone") + 1, n) for n, line in enumerate(shown, 1) if "Phone" in line)
                term.type(point(at, row))
                term.wait(lambda s: "[○] Phone push" in s and "␣ choose" not in s)
                home.write(".agentkit/secrets/notify.json", {**bot, "push": {"topic": topic}})
                term.keys("Space") if press == "Space" else term.type(click(at, row))
                term.wait(lambda s: "│ Phone push" in s and "␣ choose" in s)
                self.assertEqual(json.loads(path.read_text())["on"], "telegram")
                term.keys("Enter")
                term.wait(f"Subscribe in it to {topic}")

    def loopback(self):
        home = self.enterContext(Home())
        api = self.enterContext(Telegram(home, ""))
        box = self.enterContext(ThreadingTCPServer(("127.0.0.1", 0), cards.Session))
        threading.Thread(target=box.serve_forever, daemon=True).start()
        self.addCleanup(box.shutdown)
        box.heard, box.mails, box.replies = [], [], cards.REPLIES
        box.host, box.port = box.server_address
        term = Terminal(home, "-c", AK_AT.format(str(REPO), api.url, box.port, AK), size=(100, 24),
                        env={"NO_COLOR": "1", "AK_NOTIFY_SINK": ""}, program=sys.executable)
        term.open("Notifications")
        return home.path / ".agentkit/secrets/notify.json", term, api, box

    def leaves(self, term, api, late, typed=""):
        answer, asked, left = api._take, threading.Event(), threading.Event()
        api._take = lambda handler: asked.set() or left.wait(30) and answer(handler)
        term.type(typed)
        term.wait(lambda screen: asked.is_set() and "⏎" not in screen)
        term.keys("Escape")
        term.wait("⏎ connect")
        api.script(late)
        left.set()

    def test_a_telegram_bot_is_connected_by_its_token_and_its_start(self):
        path, term, api, _box = self.loopback()
        term.keys("Left", "Left", "Left", "Enter", *TOKEN)
        term.wait(f"  2  Paste the token it answers with\n     {TOKEN}\n  3  Open")
        api.script(502, cards.BOT)
        term.keys("Enter")
        term.wait("Telegram did not answer")

        def start():
            term.wait(f"     {'•' * 8}\n  3  Open")
            term.keys("Enter")
            return re.search(r"and press Start\n     https://t.me/acme_bot\?start=(\w{16})\n",
                             term.wait("waiting for Start"))[1]

        self.leaves(term, api, ok([message(1, f"/start {start()}", 9)]))
        api.script(cards.BOT, 502)     # the first check for Start goes unanswered
        term.keys("Enter")
        code = start()
        term.resize(40, 18)
        term.wait(f"\n     https://t.me/acme_bot?start={code[:7]}\n{code[7:]}\n")
        self.assertRegex(term.screen(copied=True), rf"start={code}\s")      # one line to copy
        self.assertFalse(path.exists())
        api.waiting = [message(2, f"/start {code}", 77)]
        term.wait(lambda s: "✓ sent" in s and "│ Telegram" in s)
        self.assertEqual(api.requests[-1].json, {"chat_id": 77, "text": "🙋 Needs you · checkout-speed"})

    def test_a_mailbox_is_connected_by_its_steps_and_gets_a_first_mail(self):
        path, term, api, box = self.loopback()
        me, password, known = "you@acme.test", cards.PASSWORD, cards.Mailbox.entry(box)
        term.keys("Left", "Enter", *"acme", "Tab", *me, "Enter")
        term.wait("a mail address reads like name@example.com")
        self.leaves(term, api, known, f"\ryou@acme.tset\r\r{password}\r")
        term.wait(lambda _screen: "quit" in box.heard)      # logged in, but too late to be kept
        box.replies = cards.REPLIES | {"AUTH": "535"}
        for to, sender, secret, server, said in (
                ("", "you@acme.tset", password, box.host, "did not take the password"),
                (me, me, password, box.host, "✓ sent"), ("phone@acme.test", me, "", "", "✓ sent")):
            api.script(*[404, (200, {}, {"Status": 3})] if server else [known])    # 3: no such name
            term.keys("Enter")
            for step, typed, shown in (
                    ("send to", to, to or sender), ("for the same", "", sender),
                    ("settings", secret, "•" * (len(secret) or 8)),
                    *[("server", server, server)] * bool(server)):
                term.wait(f"{step}\n")
                term.type("\r" + typed if step == "server" else typed)     # on nothing, asked again
                self.assertEqual("server" in term.wait(f"{step}\n     {shown}\n"), step == "server")
                term.keys("Enter")
            term.wait(said)
            self.assertEqual(path.exists(), said == "✓ sent")
            box.replies = cards.REPLIES
            if path.exists():
                self.assertLessEqual({f"From: {sender}", f"To: {to}"}, set(box.mails[-1].decode().splitlines()))
                self.assertEqual(json.loads(path.read_text())["email"]["password"], password)
                term.keys("Up", "Up", "Right", "Enter")     # its steps again
        term.type("\r\rother@acme.test\r")      # whose password is not the one saved
        term.wait("settings\n\n\n  ⏎ connect")
        term.keys("Escape", "Up", "Up")         # away to another place, and back by the pointer
        shown = term.wait("open @BotFather").splitlines()
        row = next(n for n, line in enumerate(shown, 1) if "Email" in line)
        term.type(point(shown[row - 1].index("Email") + 1, row))
        term.wait("[●] Email")
        term.keys("Enter")
        term.wait("1  Type the address to send to")
        term.type("\r\r")
        term.wait("for the same\n     other@acme.test\n")       # what was typed is still there


if __name__ == "__main__":
    unittest.main()
