"""
Tests for the PostgreSQL schema — seed data, constraints, triggers.
Uses raw SQL for structural checks (these don't go through app logic).
"""

import os

import psycopg2
import pytest

V014 = os.path.join(os.path.dirname(__file__), "..", "db", "migrations", "V014__milestone_display_names.sql")

# ── Helpers ──────────────────────────────────────────────────


def get_status_id(cur, name="active"):
    cur.execute("SELECT id FROM status WHERE name = %s", (name,))
    return cur.fetchone()[0]


def get_milestone_id(cur, name="Baptised"):
    cur.execute("SELECT id FROM milestone WHERE name = %s", (name,))
    return cur.fetchone()[0]


# ── Seed Data ────────────────────────────────────────────────


class TestSeedData:
    def test_statuses_seeded(self, db):
        with db.cursor() as cur:
            cur.execute("SELECT name FROM status ORDER BY name")
            names = [row[0] for row in cur.fetchall()]
        assert names == ["active", "inactive", "lost contact", "new contact"]

    def test_milestones_seeded(self, db):
        with db.cursor() as cur:
            cur.execute("SELECT name FROM milestone ORDER BY name")
            names = [row[0] for row in cur.fetchall()]
        assert names == ["Baptised", "Joined small group", "Leading", "Serving"]


# ── Milestone list constraints ───────────────────────────────


class TestMilestoneConstraints:
    def test_deleted_at_column_exists_and_seeds_are_live(self, db):
        with db.cursor() as cur:
            cur.execute(
                """SELECT data_type, is_nullable FROM information_schema.columns
                   WHERE table_name = 'milestone' AND column_name = 'deleted_at'"""
            )
            assert cur.fetchone() == ("timestamp with time zone", "YES")
            cur.execute("SELECT COUNT(*) FROM milestone WHERE name = 'Baptised' AND deleted_at IS NOT NULL")
            assert cur.fetchone()[0] == 0

    def test_partial_unique_index_on_lower_name(self, db):
        with db.cursor() as cur:
            cur.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'milestone_live_name_key'")
            indexdef = cur.fetchone()[0]
            assert "UNIQUE" in indexdef
            assert "lower(" in indexdef
            assert "deleted_at IS NULL" in indexdef

    def test_old_name_constraint_is_gone(self, db):
        with db.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM pg_constraint WHERE conname = 'milestone_name_key'")
            assert cur.fetchone()[0] == 0

    @pytest.mark.parametrize("name", [" padded", "padded ", "", " "])
    def test_untrimmed_or_empty_name_rejected(self, db, name):
        with db.cursor() as cur:
            with pytest.raises(psycopg2.errors.CheckViolation):
                cur.execute("INSERT INTO milestone (name) VALUES (%s)", (name,))

    @pytest.mark.parametrize("description", ["", " ", " padded", "padded "])
    def test_empty_or_untrimmed_description_rejected(self, db, description):
        with db.cursor() as cur:
            with pytest.raises(psycopg2.errors.CheckViolation):
                cur.execute("INSERT INTO milestone (name, description) VALUES ('Fresh', %s)", (description,))

    def test_null_description_allowed(self, db):
        with db.cursor() as cur:
            cur.execute("INSERT INTO milestone (name, description) VALUES ('Fresh', NULL)")

    def test_duplicate_name_ignoring_case_rejected(self, db):
        with db.cursor() as cur:
            with pytest.raises(psycopg2.errors.UniqueViolation):
                cur.execute("INSERT INTO milestone (name) VALUES ('BAPTISED')")

    def test_duplicate_allowed_once_the_other_is_deleted(self, db):
        with db.cursor() as cur:
            cur.execute("UPDATE milestone SET deleted_at = now() WHERE name = 'Baptised'")
            cur.execute("INSERT INTO milestone (name) VALUES ('baptised')")
            cur.execute("SELECT COUNT(*) FROM milestone WHERE lower(name) = 'baptised'")
            assert cur.fetchone()[0] == 2


class TestMilestoneDisplayNames:
    """V014 renames the lowercase seeds; rerun here against prepared rows."""

    def rerun_v014(self, cur):
        with open(V014) as f:
            cur.execute(f.read())

    def names(self, cur):
        cur.execute("SELECT name, deleted_at IS NOT NULL FROM milestone ORDER BY lower(name), deleted_at NULLS FIRST")
        return cur.fetchall()

    def test_live_seed_name_is_renamed(self, db):
        with db.cursor() as cur:
            cur.execute("UPDATE milestone SET name = 'leading' WHERE name = 'Leading'")
            self.rerun_v014(cur)
            cur.execute("SELECT COUNT(*) FROM milestone WHERE name = 'Leading'")
            assert cur.fetchone()[0] == 1

    def test_name_changed_through_the_app_is_kept(self, db):
        with db.cursor() as cur:
            cur.execute("UPDATE milestone SET name = 'Serves on Sundays' WHERE name = 'Serving'")
            self.rerun_v014(cur)
            assert ("Serves on Sundays", False) in self.names(cur)
            assert ("Serving", False) not in self.names(cur)

    def test_deleted_seed_is_left_alone(self, db):
        with db.cursor() as cur:
            cur.execute("UPDATE milestone SET name = 'baptised', deleted_at = now() WHERE name = 'Baptised'")
            cur.execute("INSERT INTO milestone (name) VALUES ('Baptised')")
            self.rerun_v014(cur)
            assert ("baptised", True) in self.names(cur)
            assert ("Baptised", False) in self.names(cur)

    def test_rerun_changes_nothing(self, db):
        with db.cursor() as cur:
            before = self.names(cur)
            self.rerun_v014(cur)
            assert self.names(cur) == before


# ── Foreign Key Constraints ──────────────────────────────────


class TestForeignKeys:
    def test_person_requires_valid_status(self, db):
        with db.cursor() as cur:
            fake_uuid = "00000000-0000-0000-0000-000000000000"
            with pytest.raises(psycopg2.errors.ForeignKeyViolation):
                cur.execute(
                    "INSERT INTO person (name, status_id) VALUES ('Nobody', %s)",
                    (fake_uuid,),
                )


# ── Updated-at Trigger ───────────────────────────────────────


class TestKeepLastShepherdTrigger:
    def test_trigger_exists_on_user_person(self, db):
        with db.cursor() as cur:
            cur.execute(
                """SELECT p.proname FROM pg_trigger t
                   JOIN pg_proc p ON p.oid = t.tgfoid
                   WHERE t.tgname = 'trg_user_person_keep_last_shepherd'
                     AND t.tgrelid = 'user_person'::regclass"""
            )
            assert cur.fetchone()[0] == "keep_last_shepherd"


class TestUpdatedAtTrigger:
    def test_person_updated_at_changes_on_update(self, db):
        with db.cursor() as cur:
            status_id = get_status_id(cur)
            cur.execute(
                "SELECT * FROM create_person(%s, %s)",
                ("Trigger Test", status_id),
            )
            person_id = cur.fetchone()[0]
            cur.execute("SELECT updated_at FROM person WHERE id = %s", (person_id,))
            original = cur.fetchone()[0]

            cur.execute(
                "SELECT * FROM update_person(p_id := %s, p_name := %s)",
                (person_id, "Updated Name"),
            )
            cur.execute("SELECT updated_at FROM person WHERE id = %s", (person_id,))
            updated = cur.fetchone()[0]

            assert updated >= original

    def test_prayer_burden_updated_at_on_release(self, db):
        with db.cursor() as cur:
            status_id = get_status_id(cur)
            cur.execute("SELECT * FROM create_person(%s, %s)", ("Burden Test", status_id))
            person_id = cur.fetchone()[0]

            cur.execute(
                "SELECT * FROM create_prayer_burden(%s, %s)",
                (person_id, "test burden"),
            )
            row = cur.fetchone()
            burden_id = row[0]
            original = row[4]  # created_at

            cur.execute("SELECT * FROM release_prayer_burden(%s)", (burden_id,))
            cur.execute("SELECT updated_at FROM prayer_burden WHERE id = %s", (burden_id,))
            updated = cur.fetchone()[0]

            assert updated >= original

    def test_prayer_burden_updated_at_on_unrelease(self, db):
        with db.cursor() as cur:
            status_id = get_status_id(cur)
            cur.execute("SELECT * FROM create_person(%s, %s)", ("Unrelease Test", status_id))
            person_id = cur.fetchone()[0]
            cur.execute("SELECT * FROM create_prayer_burden(%s, %s)", (person_id, "test burden"))
            burden_id = cur.fetchone()[0]
            cur.execute("SELECT * FROM release_prayer_burden(%s)", (burden_id,))
            cur.execute("SELECT updated_at FROM prayer_burden WHERE id = %s", (burden_id,))
            released_at = cur.fetchone()[0]

            cur.execute("SELECT * FROM unrelease_prayer_burden(%s)", (burden_id,))
            cur.execute("SELECT updated_at FROM prayer_burden WHERE id = %s", (burden_id,))
            assert cur.fetchone()[0] >= released_at


# ── Contact log (business rule 6) ────────────────────────────


class TestContactLog:
    def test_last_contact_date_column_is_gone(self, db):
        with db.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'person' AND column_name = 'last_contact_date'"
            )
            assert cur.fetchone()[0] == 0

    def test_contacted_at_is_a_timestamp(self, db):
        with db.cursor() as cur:
            cur.execute(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_name = 'contact_log' AND column_name = 'contacted_at'"
            )
            assert cur.fetchone()[0] == "timestamp with time zone"

    def test_deleting_person_deletes_contacts(self, db):
        with db.cursor() as cur:
            cur.execute("INSERT INTO person (name, status_id) VALUES ('Gone', %s) RETURNING id", (get_status_id(cur),))
            person_id = cur.fetchone()[0]
            cur.execute("INSERT INTO contact_log (person_id) VALUES (%s)", (person_id,))
            cur.execute("DELETE FROM person WHERE id = %s", (person_id,))
            cur.execute("SELECT count(*) FROM contact_log WHERE person_id = %s", (person_id,))
            assert cur.fetchone()[0] == 0

    def test_deleting_user_keeps_their_contacts(self, db):
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO \"user\" (name, username, password_hash) VALUES ('U', 'cl_user', 'x') RETURNING id"
            )
            user_id = cur.fetchone()[0]
            cur.execute("INSERT INTO person (name, status_id) VALUES ('Kept', %s) RETURNING id", (get_status_id(cur),))
            person_id = cur.fetchone()[0]
            cur.execute("INSERT INTO contact_log (person_id, user_id) VALUES (%s, %s)", (person_id, user_id))
            cur.execute('DELETE FROM "user" WHERE id = %s', (user_id,))
            cur.execute("SELECT user_id FROM contact_log WHERE person_id = %s", (person_id,))
            assert cur.fetchone() == (None,)

    def test_contact_note_lives_in_comment(self, db):
        with db.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM information_schema.columns WHERE table_name = 'contact_log' AND column_name = 'note'"
            )
            assert cur.fetchone()[0] == 0

    def test_deleting_contact_deletes_its_note(self, db):
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO \"user\" (name, username, password_hash) VALUES ('U', 'note_user', 'x') RETURNING id"
            )
            user_id = cur.fetchone()[0]
            cur.execute("INSERT INTO person (name, status_id) VALUES ('Noted', %s) RETURNING id", (get_status_id(cur),))
            person_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO contact_log (person_id, user_id) VALUES (%s, %s) RETURNING id", (person_id, user_id)
            )
            contact_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO comment (user_id, person_id, content, contact_log_id) VALUES (%s, %s, 'Hi', %s)",
                (user_id, person_id, contact_id),
            )
            cur.execute("DELETE FROM contact_log WHERE id = %s", (contact_id,))
            cur.execute("SELECT count(*) FROM comment WHERE person_id = %s", (person_id,))
            assert cur.fetchone()[0] == 0

    def test_one_note_per_contact(self, db):
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO \"user\" (name, username, password_hash) VALUES ('U', 'note_user2', 'x') RETURNING id"
            )
            user_id = cur.fetchone()[0]
            cur.execute("INSERT INTO person (name, status_id) VALUES ('Noted', %s) RETURNING id", (get_status_id(cur),))
            person_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO contact_log (person_id, user_id) VALUES (%s, %s) RETURNING id", (person_id, user_id)
            )
            contact_id = cur.fetchone()[0]
            insert = "INSERT INTO comment (user_id, person_id, content, contact_log_id) VALUES (%s, %s, 'Hi', %s)"
            cur.execute(insert, (user_id, person_id, contact_id))
            with pytest.raises(psycopg2.errors.UniqueViolation):
                cur.execute(insert, (user_id, person_id, contact_id))


# ── Prayer log ───────────────────────────────────────────────


class TestPrayerLog:
    def columns(self, cur):
        cur.execute(
            "SELECT column_name, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = 'prayer_log'"
        )
        return {name: (nullable, default) for name, nullable, default in cur.fetchall()}

    def test_columns(self, db):
        with db.cursor() as cur:
            columns = self.columns(cur)
        assert set(columns) == {"id", "person_id", "user_id", "prayed_at", "created_at"}
        assert columns["person_id"][0] == "NO"
        assert columns["user_id"][0] == "YES"
        assert columns["prayed_at"][0] == "NO"
        assert "now()" in columns["prayed_at"][1]
        assert "now()" in columns["created_at"][1]

    def test_prayed_at_and_created_at_default_to_now(self, db):
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO person (name, status_id) VALUES ('Prayed', %s) RETURNING id", (get_status_id(cur),)
            )
            person_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO prayer_log (person_id) VALUES (%s) RETURNING prayed_at = now(), created_at = now(), user_id",
                (person_id,),
            )
            assert cur.fetchone() == (True, True, None)

    def test_person_required(self, db):
        with db.cursor() as cur:
            with pytest.raises(psycopg2.errors.NotNullViolation):
                cur.execute("INSERT INTO prayer_log (person_id) VALUES (NULL)")

    def test_deleting_person_deletes_prayers(self, db):
        with db.cursor() as cur:
            cur.execute("INSERT INTO person (name, status_id) VALUES ('Gone', %s) RETURNING id", (get_status_id(cur),))
            person_id = cur.fetchone()[0]
            cur.execute("INSERT INTO prayer_log (person_id) VALUES (%s), (%s)", (person_id, person_id))
            cur.execute("DELETE FROM person WHERE id = %s", (person_id,))
            cur.execute("SELECT count(*) FROM prayer_log WHERE person_id = %s", (person_id,))
            assert cur.fetchone()[0] == 0

    def test_deleting_user_keeps_their_prayers(self, db):
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO \"user\" (name, username, password_hash) VALUES ('U', 'pl_user', 'x') RETURNING id"
            )
            user_id = cur.fetchone()[0]
            cur.execute("INSERT INTO person (name, status_id) VALUES ('Kept', %s) RETURNING id", (get_status_id(cur),))
            person_id = cur.fetchone()[0]
            cur.execute("INSERT INTO prayer_log (person_id, user_id) VALUES (%s, %s)", (person_id, user_id))
            cur.execute('DELETE FROM "user" WHERE id = %s', (user_id,))
            cur.execute("SELECT user_id FROM prayer_log WHERE person_id = %s", (person_id,))
            assert cur.fetchall() == [(None,)]


# ── Person checks ────────────────────────────────────────────


class TestPersonChecks:
    @pytest.mark.parametrize(
        "name, age, year_met",
        [
            ("", None, None),
            ("   ", None, None),
            ("Aged", -1, None),
            ("Aged", 121, None),
            ("Met", None, 1899),
        ],
    )
    def test_out_of_range_rejected(self, db, name, age, year_met):
        with db.cursor() as cur:
            with pytest.raises(psycopg2.errors.CheckViolation):
                cur.execute(
                    "INSERT INTO person (name, age, year_met, status_id) VALUES (%s, %s, %s, %s)",
                    (name, age, year_met, get_status_id(cur)),
                )

    @pytest.mark.parametrize("age, year_met", [(0, 1900), (120, None), (None, None)])
    def test_bounds_and_nulls_allowed(self, db, age, year_met):
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO person (name, age, year_met, status_id) VALUES ('Ok', %s, %s, %s)",
                (age, year_met, get_status_id(cur)),
            )

    def test_create_person_rejects_a_future_year(self, db):
        with db.cursor() as cur:
            with pytest.raises(psycopg2.errors.CheckViolation):
                cur.execute(
                    "SELECT * FROM create_person('Later', %s, NULL, extract(year FROM now() + interval '14 hours')::int + 1)",
                    (get_status_id(cur),),
                )

    def test_create_person_allows_this_year(self, db):
        with db.cursor() as cur:
            cur.execute(
                "SELECT year_met FROM create_person('Now', %s, NULL, extract(year FROM now())::int)",
                (get_status_id(cur),),
            )
            assert cur.fetchone()[0] is not None

    def test_update_person_rejects_a_future_year(self, db):
        with db.cursor() as cur:
            cur.execute("SELECT id FROM create_person('Later', %s)", (get_status_id(cur),))
            person_id = cur.fetchone()[0]
            with pytest.raises(psycopg2.errors.CheckViolation):
                cur.execute(
                    "SELECT * FROM update_person(p_id := %s, p_year_met := extract(year FROM now() + interval '14 hours')::int + 1)",
                    (person_id,),
                )
