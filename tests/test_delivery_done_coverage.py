"""A done check counts an ask once, however many gaps leave it open, and keeps each gap's reason."""

from contextlib import closing
import json
import sqlite3
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation


class DeliveryDoneCoverage(unittest.TestCase):
    def test_only_duplicate_owner_findings_and_bad_quotes_drop_out(self):
        with Home() as home:
            home.env.update(LC_ALL="C", PYTHONUTF8="0")
            akconfig.write(home, ["opus"])
            seat = Seat(home, alive=False)
            ask = "Email a receipt for café orders and archive a copy."
            repeated = "\n".join([ask] * 4)
            other = "Include the total."
            home.write(conversation(home, seat), "".join(
                json.dumps({"type": "user", "timestamp": f"2026-11-05T10:0{n}:00Z",
                            "message": {"role": "user", "content": text}}) + "\n"
                for n, text in enumerate((repeated, repeated, other))))

            def finding(site, what="No receipt", why="Needed for expenses", quote=ask):
                return ["finding", site, what, why, "--quote", quote]

            kept = [finding("owner/1.md:1"),
                    finding("owner/1.md:1", what="No archive copy"),
                    finding("owner/1.md:1", why="Needed for audits"),
                    finding("owner/1.md:2", what="No email"),
                    finding("owner/1.md:3", why="Needed for returns"),
                    finding("owner/1.md:1", quote="a receipt"),
                    finding("owner/2.md:1"),
                    *(finding(site, why=f"Seen at {site}") for site in (
                        "conversation.md:1", "conversation.md:2", "notes.md:1", "notes.md:2"))]
            # Only the third message asked for the total, whatever the turn wrote into the first.
            fake = fakeadapter.install(home, claude={
                "write": {"owner/1.md": repeated + "\n" + other, "notes.md": repeated},
                "hand_in": [*kept, finding("owner/1.md:4"), finding("owner/1.md:5", quote=other),
                            finding("owner/1.md:1"), finding("notes.md:1", what="No email"), ["done"]],
                "final": "Checked."})["claude"]
            done = home.ak("orch", "check", seat.name)
            self.assertEqual(done.code, 1, done.out + done.err)
            codes = [report["code"] for report in fake.runs()[0]["hand_ins"]]
            self.assertEqual(codes, [0] * (len(kept) + 1) + [2, 2, 2, 0])
            words = f'  the owner: "{ask}"\n'      # of both messages, so said once
            self.assertEqual(done.out, f"{seat.name}: 5 things its owner asked not in its work\n- No receipt\n"
                             f'{words}    owner/1.md\n    owner/2.md\n  the owner: "a receipt"\n'
                             f'- No archive copy\n{words}- No email\n{words}'
                             .replace("é", r"\xe9"))
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db:
                self.assertEqual(db.execute("SELECT gaps FROM done_checks").fetchall(), [(5,)])
            gaps = json.loads((home.path / f".agentkit/state/answers-{seat.name}.json").read_text())["gaps"]
            self.assertCountEqual([why for rows in gaps.values() for _, why, _ in rows], [row[3] for row in kept])


if __name__ == "__main__":
    unittest.main()
