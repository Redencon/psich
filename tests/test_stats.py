import datetime as dtt
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
  sys.path.insert(0, str(REPO_ROOT))

from sql_base import DatabaseManager, DATE_FORMAT
from sql_classes import Group, Response


def _seed_sample_data(dbm: DatabaseManager) -> None:
  """Populate users, groups, demographic metadata, and dated responses."""
  dbm.new_user(1, "alice", "Alice")
  dbm.new_user(2, "bob", "Bob")
  dbm.new_user(3, "carol", "Carol")
  dbm.new_user(4, "dave", "Dave")

  dbm.create_group("math", "Math Club", "Mathematics students")
  dbm.create_group("music", "Music Club", "Musicians")
  dbm.create_group("empty", "Empty Group", "No members yet")

  dbm.add_user_to_group(1, "math")
  dbm.add_user_to_group(2, "math")
  dbm.add_user_to_group(2, "music")
  dbm.add_user_to_group(3, "music")

  # Demographics
  dbm.dem_response(1, "sex", "Female")
  dbm.dem_response(1, "year", "1")
  dbm.dem_response(2, "sex", "Male")
  dbm.dem_response(2, "year", "2")
  dbm.dem_response(3, "sex", "Female")
  dbm.dem_response(3, "year", "1")
  dbm.dem_response(4, "sex", "Another")
  dbm.dem_response(4, "year", "3")

  # Dated responses across weekdays:
  # 2026-03-02 = Monday (0), 2026-03-04 = Wednesday (2), 2026-03-07 = Saturday (5)
  rows = [
    (1, "2026-03-02", "10:00", "mood", 1),
    (1, "2026-03-04", "10:00", "mood", 3),
    (2, "2026-03-02", "12:00", "mood", 3),
    (2, "2026-03-07", "12:00", "mood", 5),
    (3, "2026-03-04", "14:00", "mood", 0),
    (4, "2026-03-07", "18:00", "mood", 6),
    # Non-mood response should be excluded when filtering tpe="mood"
    (1, "2026-03-02", "11:00", "health", 6),
  ]
  with Session(dbm.engine) as session:
    for uid, date_str, time_str, tpe, score in rows:
      session.add(Response(uid=uid, date=date_str, time=time_str, tpe=tpe, score=score))
    session.commit()


def test_group_stats_aggregation(tmp_path):
  dbm = DatabaseManager(str(tmp_path / "test.sqlite"))
  _seed_sample_data(dbm)

  stats = dbm.get_group_stats(tpe="mood")
  by_tag = {item["tag"]: item for item in stats}

  assert set(by_tag.keys()) == {"math", "music", "empty"}

  math = by_tag["math"]
  assert math["name"] == "Math Club"
  assert math["member_count"] == 2
  assert math["respondent_count"] == 2
  assert math["response_count"] == 4
  assert math["average_score"] == pytest.approx((1 + 3 + 3 + 5) / 4)
  assert math["distribution"][1] == 1
  assert math["distribution"][3] == 2
  assert math["distribution"][5] == 1

  music = by_tag["music"]
  assert music["member_count"] == 2
  assert music["respondent_count"] == 2
  assert music["response_count"] == 3
  assert music["average_score"] == pytest.approx((3 + 5 + 0) / 3)

  empty = by_tag["empty"]
  assert empty["member_count"] == 0
  assert empty["respondent_count"] == 0
  assert empty["response_count"] == 0
  assert empty["average_score"] is None
  assert sum(empty["distribution"].values()) == 0

  # Single-group + date range filter
  filtered = dbm.get_group_stats(
    tag="math", tpe="mood", start_date="2026-03-03", end_date="2026-03-07"
  )
  assert len(filtered) == 1
  assert filtered[0]["response_count"] == 2
  assert filtered[0]["average_score"] == pytest.approx((3 + 5) / 2)


def test_weekday_stats_aggregation(tmp_path):
  dbm = DatabaseManager(str(tmp_path / "test.sqlite"))
  _seed_sample_data(dbm)

  all_weekdays = dbm.get_weekday_stats(tpe="mood")
  assert len(all_weekdays) == 7
  assert [d["weekday"] for d in all_weekdays] == list(range(7))
  assert all_weekdays[0]["weekday_name"] == "Monday"
  assert all_weekdays[6]["weekday_name"] == "Sunday"

  # Monday (2026-03-02): uid 1 (1), uid 2 (3) -> avg 2.0
  assert all_weekdays[0]["response_count"] == 2
  assert all_weekdays[0]["average_score"] == pytest.approx(2.0)

  # Wednesday (2026-03-04): uid 1 (3), uid 3 (0) -> avg 1.5
  assert all_weekdays[2]["response_count"] == 2
  assert all_weekdays[2]["average_score"] == pytest.approx(1.5)

  # Saturday (2026-03-07): uid 2 (5), uid 4 (6) -> avg 5.5
  assert all_weekdays[5]["response_count"] == 2
  assert all_weekdays[5]["average_score"] == pytest.approx(5.5)

  # Days with no answers
  assert all_weekdays[1]["response_count"] == 0
  assert all_weekdays[1]["average_score"] is None

  # User-filtered weekday stats
  user1 = dbm.get_weekday_stats(uid=1, tpe="mood")
  assert user1[0]["response_count"] == 1
  assert user1[0]["average_score"] == pytest.approx(1.0)
  assert user1[2]["response_count"] == 1
  assert user1[2]["average_score"] == pytest.approx(3.0)
  assert user1[5]["response_count"] == 0

  # Group-filtered weekday stats (music has uid 2 & 3)
  music_weekdays = dbm.get_weekday_stats(tpe="mood", group_tag="music")
  assert music_weekdays[0]["response_count"] == 1  # uid 2 on Mon
  assert music_weekdays[2]["response_count"] == 1  # uid 3 on Wed
  assert music_weekdays[5]["response_count"] == 1  # uid 2 on Sat
  assert music_weekdays[5]["average_score"] == pytest.approx(5.0)


def test_demography_stats_aggregation(tmp_path):
  dbm = DatabaseManager(str(tmp_path / "test.sqlite"))
  _seed_sample_data(dbm)

  sex_stats = dbm.get_demography_stats("sex", tpe="mood")
  by_val = {item["value"]: item for item in sex_stats}
  assert set(by_val.keys()) == {"Female", "Male", "Another"}

  assert by_val["Female"]["key"] == "sex"
  assert by_val["Female"]["user_count"] == 2  # uid 1 and uid 3
  assert by_val["Female"]["response_count"] == 3  # scores 1, 3, 0
  assert by_val["Female"]["average_score"] == pytest.approx((1 + 3 + 0) / 3)

  assert by_val["Male"]["user_count"] == 1
  assert by_val["Male"]["response_count"] == 2  # scores 3, 5
  assert by_val["Male"]["average_score"] == pytest.approx(4.0)

  assert by_val["Another"]["user_count"] == 1
  assert by_val["Another"]["response_count"] == 1
  assert by_val["Another"]["average_score"] == pytest.approx(6.0)

  # Accepts explicit "demog." prefix and date filter
  year_stats = dbm.get_demography_stats(
    "demog.year", tpe="mood", start_date="2026-03-04", end_date="2026-03-07"
  )
  by_year = {item["value"]: item for item in year_stats}
  assert by_year["1"]["response_count"] == 2  # uid 1 (3) + uid 3 (0)
  assert by_year["1"]["average_score"] == pytest.approx(1.5)
  assert by_year["2"]["response_count"] == 1  # uid 2 (5)
  assert by_year["3"]["response_count"] == 1  # uid 4 (6)


def test_dashboard_helpers_and_callbacks(tmp_path, monkeypatch):
  monkeypatch.chdir(tmp_path)
  import dashboard

  test_dbm = DatabaseManager(str(tmp_path / "dash_test.sqlite"))
  _seed_sample_data(test_dbm)
  monkeypatch.setitem(dashboard.dbms, "nastya", test_dbm)

  drange = ["2026-03-02", "2026-03-04", "2026-03-07"]

  w_df = dashboard.get_weekday_stats_df("nastya", drange=drange)
  assert len(w_df) == 7
  assert set(["weekday", "weekday_name", "response_count", "average_score"]).issubset(w_df.columns)
  assert int(w_df.loc[w_df["weekday_name"] == "Monday", "response_count"].iloc[0]) == 2

  g_df = dashboard.get_group_stats_df("nastya", drange=drange)
  assert set(g_df["tag"]) == {"math", "music", "empty"}

  d_df = dashboard.get_demography_stats_df("nastya", demog_key="sex", drange=drange)
  # Normalized via clean_demog_value: Female->Женский, Male->Мужской, Another->Другое
  assert set(d_df["value"]) == {"Женский", "Мужской", "Другое"}
  assert int(d_df.loc[d_df["value"] == "Женский", "response_count"].iloc[0]) == 3

  fig_w, fig_g, fig_d = dashboard.build_in_depth_stats(
    "nastya", "2026-03-02", "2026-03-07", "sex", 0
  )
  assert len(fig_w.data) >= 1
  assert len(fig_g.data) >= 1
  assert len(fig_d.data) >= 1

  # Empty date range should still render cleanly without raising
  fig_w_e, fig_g_e, fig_d_e = dashboard.build_in_depth_stats(
    "nastya", "2020-01-01", "2020-01-02", "sex", 0
  )
  assert fig_w_e is not None
  assert fig_g_e is not None
  assert fig_d_e is not None


def test_bot_weekday_stats_callback(tmp_path, monkeypatch):
  repo_root = Path(__file__).resolve().parent.parent
  secret_path = tmp_path / "secret.json"
  db_path = tmp_path / "bot.sqlite"
  users_dir = tmp_path / "users"
  users_dir.mkdir()
  (tmp_path / "surveys").mkdir()
  for name in ("loc.yaml", "pool2.json", "skins.json"):
    (tmp_path / name).write_text((repo_root / name).read_text(encoding="utf-8"), encoding="utf-8")

  secret_path.write_text(
    json.dumps(
      {
        "TOKEN": "123456:TESTTOKEN",
        "ADMIN": 999,
        "ARBITRARY_THRESHOLD": 3,
        "CHAT": 999,
        "SURVEY_FOLDER": str(tmp_path / "surveys"),
        "POOL_FILE": str(tmp_path / "pool2.json"),
        "START_FILE": "start",
        "LOC_FILE": str(tmp_path / "loc.yaml"),
        "DOMEN": None,
        "DB_PATH": str(db_path),
        "SMTP_SERVER": "",
        "SMTP_PORT": 0,
        "SMTP_USERNAME": "",
        "SMTP_PASSWORD": "",
      }
    ),
    encoding="utf-8",
  )

  monkeypatch.chdir(tmp_path)
  monkeypatch.setattr(sys, "argv", ["demo_bot.py", str(secret_path)])
  sys.modules.pop("demo_bot", None)
  import demo_bot

  _seed_sample_data(demo_bot.poll_users)

  sent_messages = []
  monkeypatch.setattr(demo_bot.bot, "send_message", lambda cid, text, **kw: sent_messages.append((cid, text, kw)))
  monkeypatch.setattr(demo_bot.bot, "answer_callback_query", lambda *a, **kw: None)

  # /stats should include the weekday stats button (SS_W)
  msg = MagicMock()
  msg.text = "/stats"
  msg.chat.id = 1
  msg.from_user.id = 1
  msg.from_user.language_code = "en"
  demo_bot.stats(msg)

  assert len(sent_messages) == 1
  markup = sent_messages[0][2]["reply_markup"]
  callbacks = [btn.callback_data for row in markup.keyboard for btn in row]
  assert "SS_W" in callbacks

  # Clicking SS_W sends formatted weekday & group stats for user 1
  call = MagicMock()
  call.id = "cb1"
  call.data = "SS_W"
  call.from_user.id = 1
  call.from_user.language_code = "en"
  call.message.chat.id = 1
  call.message.id = 42
  call.message.text = "Your record for this month 3/2026:\n..."
  call.message.reply_markup = markup
  demo_bot.switch_calendar(call)

  assert len(sent_messages) == 2
  reply_text = sent_messages[1][1]
  assert "Mon" in reply_text
  assert "Wed" in reply_text
  assert "Math Club" in reply_text


def test_formatting_helpers_and_empty_states(tmp_path):
  from sql_base import format_group_stats, format_weekday_stats
  from local import LocalizedStrings

  repo_root = Path(__file__).resolve().parent.parent
  service = LocalizedStrings(str(repo_root / "loc.yaml")).service

  dbm = DatabaseManager(str(tmp_path / "empty.sqlite"))
  dbm.new_user(10, "user10", "User10")

  empty_w = dbm.get_weekday_stats(uid=10)
  assert format_weekday_stats(empty_w, "ru", service_texts=service["ru"]) == service["ru"]["weekday_stats_empty"]
  assert format_group_stats([], "en", service_texts=service["en"]) == service["en"]["group_stats_empty"]

  _seed_sample_data(dbm)
  ru_w = format_weekday_stats(dbm.get_weekday_stats(uid=1), "ru", service_texts=service["ru"])
  assert "Пн:" in ru_w
  assert "Ср:" in ru_w
  ru_g = format_group_stats(dbm.get_group_stats(tag="math"), "ru", service_texts=service["ru"])
  assert "Math Club (math):" in ru_g

