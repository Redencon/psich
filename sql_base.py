from sql_classes import *
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.exc import NoResultFound
from sqlalchemy import func
import time
import datetime as dtt
import random
from typing import Any, Final, Optional
from local import UsefulStrings, LocalizedStrings
from telebot import types
from telebot import TeleBot as Telebot
from telebot.apihelper import ApiException, ApiTelegramException


DATE_FORMAT = "%Y-%m-%d"
MIN_POLL_DISTANCE: Final[int] = 60
WEEKDAY_NAMES: Final[tuple[str, ...]] = (
  "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"
)
WEEKDAY_SHORT_LOCALIZED: Final[dict[str, tuple[str, ...]]] = {
  "ru": ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"),
  "en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
}


def _aggregate_scores(scores: list[int]) -> dict[str, Any]:
  """Aggregate response scores into count, average, and 0..6 distribution."""
  distribution: dict[int, int] = {i: 0 for i in range(7)}
  for score in scores:
    distribution[score] = distribution.get(score, 0) + 1
  count = len(scores)
  return {
    "response_count": count,
    "average_score": (sum(scores) / count) if count else None,
    "distribution": distribution,
  }


def _format_avg_badge(average_score: Optional[float], hearts: list[str]) -> str:
  """Format an average score with its rounded mood icon."""
  if average_score is None:
    return "—"
  idx = max(0, min(len(hearts) - 1, round(average_score)))
  return f"{hearts[idx]} {average_score:.2f}"


def format_weekday_stats(
  stats: list[dict[str, Any]],
  lang: str = "ru",
  hearts: Optional[list[str]] = None,
  service_texts: Optional[dict[str, Any]] = None,
) -> str:
  """Render per-weekday mood statistics into a user-facing message."""
  palette = hearts or UsefulStrings.hearts["mood"]
  labels = WEEKDAY_SHORT_LOCALIZED.get(lang, WEEKDAY_SHORT_LOCALIZED["en"])
  texts = service_texts or LocalizedStrings().service.get(lang, LocalizedStrings().service["en"])
  if not any(item["response_count"] > 0 for item in stats):
    return texts.get("weekday_stats_empty", "No responses recorded yet.")
  lines = [texts.get("weekday_stats", "Weekday stats:")]
  for item in stats:
    label = labels[item["weekday"]]
    badge = _format_avg_badge(item["average_score"], palette)
    lines.append(f"{label}: {badge} ({item['response_count']})")
  return "\n".join(lines)


def format_group_stats(
  stats: list[dict[str, Any]],
  lang: str = "ru",
  hearts: Optional[list[str]] = None,
  service_texts: Optional[dict[str, Any]] = None,
) -> str:
  """Render per-group mood statistics into a user-facing message."""
  palette = hearts or UsefulStrings.hearts["mood"]
  texts = service_texts or LocalizedStrings().service.get(lang, LocalizedStrings().service["en"])
  if not stats:
    return texts.get("group_stats_empty", "No group statistics available.")
  lines = [texts.get("group_stats", "Group stats:")]
  for item in stats:
    badge = _format_avg_badge(item["average_score"], palette)
    lines.append(
      f"{item['name']} ({item['tag']}): {badge} ({item['response_count']})"
    )
  return "\n".join(lines)


class DatabaseManager:
  """SQLA database management"""

  def __init__(self, url="", debug=False) -> None:
    self.engine = create_engine(f"sqlite:///{url}", echo=debug)
    Base.metadata.create_all(self.engine)

  def _get_user_by_uid(self, session: Session, uid: int) -> User:
    user = session.scalars(
        select(User)
        .where(User.uid == uid)
      ).one()
    return user

  def add_response(self, uid: int, _type: str, score: int):
    with Session(self.engine) as session:
      user = self._get_user_by_uid(session, uid)
      
      # Record the score
      response = Response(
        user=user,
        date=time.strftime(DATE_FORMAT),
        time=time.strftime("%H:%M"),
        tpe=_type,
        score=score
      )
      session.add(response)
      session.commit()

  def get_today_status(self, uid):
    today = time.strftime(DATE_FORMAT)
    with Session(self.engine) as session:
      user = self._get_user_by_uid(session, uid)
      responses = session.scalars(
        select(Response)
        .where(Response.user == user)
        .where(Response.date == today)
      ).all()
      if not responses:
        return None
      c, s  = 0, 0
      for response in responses:
        c += 1
        s += response.score
      return round(s/c)

  def get_day_response(self, uid: int, day: dtt.date):
    with Session(self.engine) as session:
        res = session.scalars(
          select(Response.score)
          .where(Response.uid == uid)
          .where(Response.tpe == "mood")
          .where(Response.date == day.strftime(DATE_FORMAT))
        ).all()
    return sum(res) / len(res) if res else None
    

  def add_poll(self, uid: int, time: str, _type: str):
    def far_enough(time1: str, time2: str) -> bool:
      h1, m1 = map(int, time1.split(":"))
      h2, m2 = map(int, time2.split(":"))
      mindiff = abs((h2 - h1) * 60 + m2 - m1)
      return mindiff >= MIN_POLL_DISTANCE
    with Session(self.engine) as session:
      user = self._get_user_by_uid(session, uid)
      poll_times = session.scalars(
        select(Poll.time)
        .where(Poll.user == user)
        .where(Poll.tpe == _type)
      ).all()
      for time2 in poll_times:
        if not far_enough(time, time2):
          return False
      poll = Poll(user = user, time = time, tpe = _type)
      session.add(poll)
      session.commit()

  def rm_poll(self, uid, time, tpe):
    with Session(self.engine) as session:
      user = self._get_user_by_uid(session, uid)
      poll = session.scalars(
        select(Poll)
        .where(Poll.user == user)
        .where(Poll.time == time)
        .where(Poll.tpe == tpe)
      ).one()
      session.delete(poll)
      session.commit()

  def get_active_users(self):
    with Session(self.engine) as session:
      return session.scalars(
        select(Poll.uid)
        .distinct()
      ).all()

  def get_pending_polls(self, uid: int):
    def was_before(poll_time: str):
      poll_h, poll_m = map(int, poll_time.split(":"))
      now = time.localtime()
      now_h = now.tm_hour
      now_m = now.tm_min
      del now
      return now_h > poll_h or (now_h == poll_h and now_m >= poll_m)

    today = time.strftime(DATE_FORMAT)
    
    with Session(self.engine) as session:
      user = self._get_user_by_uid(session, uid)
      poll_types = session.scalars(
        select(Poll.tpe)
        .where(Poll.user == user)
        .distinct()
      ).all()
      needed_types: list[str] = []
      for tpe in poll_types:
        try:
          last_day = session.scalars(
            select(LastDay)
            .where(LastDay.tpe == tpe)
            .where(LastDay.user == user)
          ).one()
        except NoResultFound:
          last_day = LastDay(user=user, tpe=tpe, date=today)
          session.add(last_day)
        poll_times = session.scalars(
          select(Poll.time)
          .where(Poll.tpe == tpe)
          .where(Poll.user == user)
        ).all()
        polls_needed_for_today_count = 0
        for poll_time in poll_times:
          if was_before(poll_time):
            polls_needed_for_today_count += 1

        if last_day.date != today:
          # Date bump
          last_day.count = 0
          last_day.date = today
        session.commit()
        if last_day.count < polls_needed_for_today_count:
          needed_types.append(tpe)
    return needed_types

  def get_user_polls(self, uid):
    with Session(self.engine) as session:
      user = self._get_user_by_uid(session, uid)
      return session.scalars(
        select(Poll)
        .where(Poll.user == user)
      ).all()

  def get_user_timezone(self, uid):
    with Session(self.engine) as session:
      try:
        meta = session.scalars(
          select(Meta.value)
          .where(Meta.uid == uid)
          .where(Meta.key == "demog.place")
        ).one()
      except NoResultFound:
        return 0
    if meta is None:
      return 0
    if meta == "Australia":
      return 7
    if meta == "East coast America":
      return -11
    if meta == "West coast America":
      return -8
    if meta == "East Europe":
      return -1
    if meta == "West Europe":
      return -2
    if meta == "UK":
      return -3
    if meta == "Australia":
      return 7
    if meta in ("Moscow", "Russia"):
      return 0
    return 0
      
  def get_meta(self, uid: int, key: str) -> "str|None":
    with Session(self.engine) as session:
      try:
        return session.scalars(
          select(Meta.value)
          .where(Meta.uid == uid)
          .where(Meta.key == key)
        ).one()
      except NoResultFound:
        return None

  def set_meta(self, uid: int, key: str, value: str):
    with Session(self.engine) as session:
      try:
        meta = session.scalars(
          select(Meta)
          .where(Meta.uid == uid)
          .where(Meta.key == key)
        ).one()
        meta.value = value
      except NoResultFound:
        meta = Meta(uid=uid, key=key, value=value)
        session.add(meta)
      session.commit()

  def get_user_calendar(self, uid: int, tpe: str):
    with Session(self.engine) as session:
      user = self._get_user_by_uid(session, uid)
      scores = (
        session
        .query(func.avg(Response.score), Response.date)
        .where(Response.user == user)
        .where(Response.tpe == tpe)
        .group_by(Response.date)
      ).all()
    return {date: round(avg_score) for avg_score, date in scores}

  def get_user_calendar_string(self, uid, month, year, default=False):
    def days_in_month(month, year):
      if month == 2:
        if year % 4 == 0:
          return 29
        return 28
      if month in (1, 3, 5, 7, 8, 10, 12):
        return 31
      return 30
    user_calendar = self.get_user_calendar(uid, "mood")
    stamp = time.mktime((year, month, 1, 0, 0, 0, 0, 0, -1))
    time_struct = time.localtime(stamp)
    grey = (time_struct.tm_wday - 1 + 1) % 7
    month = [
      time.strftime(
        DATE_FORMAT, time.strptime(f"{year}-{month}-{i}", "%Y-%m-%d")
      )
      for i in range(1, days_in_month(month, year) + 1)
    ]
    
    if default:
      hearts = UsefulStrings.colorcoding
    else:
      with Session(self.engine) as session:
        hearts = self._get_user_by_uid(session, uid).hearts.split("|")
      hearts.append("⬜")
    stat = [user_calendar[i] if i in user_calendar else 7 for i in month]
    text = [["⚫"] * grey]
    for s in stat:
      if len(text[-1]) == 7:
        text.append([])
      text[-1].append(hearts[s])
    text[-1] += ["⚫"] * (7 - len(text[-1]))
    text = "\n".join(["".join(a) for a in text])
    return text

  def get_user_hearts(self, uid: int) -> list[str]:
    with Session(self.engine) as session:
      return self._get_user_by_uid(session, uid).hearts.split("|")

  def set_user_hearts(self, uid: int, hearts: list[str]):
    with Session(self.engine) as session:
      user = self._get_user_by_uid(session, uid)
      user.hearts = "|".join(hearts)
      session.commit()

  def create_group(self, tag: str, name: str, description: str = "") -> Group:
    """Create a group if it does not already exist and return it."""
    with Session(self.engine) as session:
      existing = session.scalars(
        select(Group).where(Group.tag == tag)
      ).one_or_none()
      if existing is not None:
        session.expunge(existing)
        return existing
      group = Group(tag=tag, name=name, description=description)
      session.add(group)
      session.commit()
      session.refresh(group)
      session.expunge(group)
      return group

  def get_user_groups(self, uid: int) -> list[Group]:
    """Return all groups the user belongs to, ordered by tag."""
    with Session(self.engine) as session:
      groups = session.scalars(
        select(Group)
        .join(association_table, association_table.c.right_id == Group.tag)
        .where(association_table.c.left_id == uid)
        .order_by(Group.tag)
      ).all()
      for group in groups:
        session.expunge(group)
      return list(groups)

  def add_user_to_group(self, uid: int, tag: str):
    with Session(self.engine) as session:
      user = self._get_user_by_uid(session, uid)
      group = session.scalars(
        select(Group)
        .where(Group.tag == tag)
      ).one()
      group.users.append(user)
      session.commit()

  def rm_user_to_group(self, uid: int, tag: str):
    with Session(self.engine) as session:
      user = self._get_user_by_uid(session, uid)
      group = session.scalars(
        select(Group)
        .where(Group.tag == tag)
      ).one()
      group.users.remove(user)
      session.commit()

  def is_user_verified(self, uid: int):
    with Session(self.engine) as session:
      try:
        ver = session.scalars(
          select(Meta.value)
          .where(Meta.key == "verified")
          .where(Meta.uid == uid)
        ).one()
      except NoResultFound:
        return False
      return ver == "True"

  def needed_polls_stack(self):
    polls: list[tuple[int, str]] = []
    with Session(self.engine) as session:
      users = session.scalars(select(User)).all()
    for user in users:
      for poll in self.get_pending_polls(user.uid):
        polls.append((user.uid, poll))
    return polls

  def get_lang(self, tb_user: types.User):
    with Session(self.engine) as session:
      tlc = tb_user.language_code
      try:
        user = self._get_user_by_uid(session, tb_user.id)
      except NoResultFound:
        if tlc in ("ru", "en"):
          return tlc
        else:
          return "en"
      try:
        lang = session.scalars(
          select(Meta)
          .where(Meta.uid == user.uid)
          .where(Meta.key == "lang")
        ).one()
      except NoResultFound:
        lang = Meta(
          uid=user.uid, key="lang",
          value=(
            "en"
            if tlc not in ("ru", "en")
            else tlc
          )
        )
        session.add(lang)
        session.commit()
      return lang.value

  def send_poll(
    self,
    bot: Telebot, uid: int,
    tpe: str = "mood", lang="ru", manual=False
  ):
    service = LocalizedStrings().service
    today = time.strftime(DATE_FORMAT)
    with Session(self.engine) as session:
      user = self._get_user_by_uid(session, uid)
      hearts = user.hearts.split("|")
    if tpe == "health":
      hearts = UsefulStrings.hearts[tpe]  # Update to retrieve from user_settings
    if lang is None:
      lang = "en"
    scale: str = service[lang]["poll"][tpe]
    if tpe == "mood":
      scale = scale.format(*hearts)
    text = f'{today}\n{scale}'
    markup = types.InlineKeyboardMarkup([[
      types.InlineKeyboardButton(
        hearts[i], callback_data=f"DS_{tpe[0]}_{i}", style=("danger" if i==0 else None)
      )
      for i in range(7)
    ]])
    try:
      bot.send_message(uid, text, reply_markup=markup)
      if not manual:
        with Session(self.engine) as session:
          user = self._get_user_by_uid(session, uid)
          try:
            last = session.scalars(
              select(LastDay)
              .where(LastDay.user == user)
              .where(LastDay.tpe == tpe)
            ).one()
          except NoResultFound:
            last = LastDay(user=user, tpe=tpe, date=today)
            session.add(last)
          if last.date != today:
            last.date = today
            last.count = 0
          last.count += 1
          session.commit()
    except ApiException:
      with Session(self.engine) as session:
        user = self._get_user_by_uid(session, uid)
        for poll in session.scalars(
          select(Poll)
          .where(Poll.user == user)
        ).all():
          session.delete(poll)
        session.commit()

  def send_polls(self, bot: Telebot):
    if time.localtime().tm_min % 5 != 0:
      return
    for user_id, tpe in self.needed_polls_stack():
      with Session(self.engine) as session:
        try:
          lang = session.scalars(
            select(Meta.value)
            .where(Meta.key == "lang")
            .where(Meta.uid == user_id)
          ).one()
        except NoResultFound:
          lang = "ru"
      self.send_poll(bot, user_id, tpe, lang)

  def update_admin(self, bot: Telebot, tpe, ADMIN: int):
    today = time.strftime(DATE_FORMAT)
    with Session(self.engine) as session:
      tpe_data = (
        session
        .query(
          Response.tpe,
          func.count(Response.score),
          func.sum(Response.score))
        .where(Response.date == today)
        .group_by(Response.tpe)
      ).all()
      text = "{}\n{}".format(
        today,
        "\n".join([
          "\n".join((
            "Статистика по {}:".format(tpe),
            "Ответов: {}, Среднее: {}".format(
              cnt, UsefulStrings.hearts[tpe][round(ttl / cnt)]
            ),
          ))
          for tpe, cnt, ttl in tpe_data
        ]),
      )
      try:
        adm_tracker = session.scalars(
          select(Tracker)
          .where(Tracker.tpe == "ADMIN")
        ).one()
      except NoResultFound:
        message = bot.send_message(ADMIN, text)
        assert message.text is not None
        adm_tracker = Tracker(
          tpe="ADMIN", chat_id=ADMIN,
          message_id=message.id, current_text=message.text)
        session.add(adm_tracker)
        session.commit()
      if adm_tracker.current_text == text:
        return
      try:
        bot.edit_message_text(text, ADMIN, adm_tracker.message_id)
      except ApiTelegramException:
        message = bot.send_message(ADMIN, text)
        assert message.text is not None
        adm_tracker.message_id = message.id
        adm_tracker.current_text = message.text
        session.commit()
      user_trackers = session.scalars(
        select(Tracker)
        .where(Tracker.tpe == tpe)
      ).all()
      # for tracker in user_trackers:
      #   try:
      #     a = session.scalars(
      #       select(Meta.value)
      #       .where(Meta.uid == tracker.chat_id)
      #       .where(Meta.key == "lang")
      #     ).one()
      #   except NoResultFound:
      #     a = "en"
      #   text = self.tracker_text(tpe, a)
      #   if text == tracker.current_text:
      #     continue
      #   try:
      #     bot.edit_message_text(
      #       text,
      #       tracker.chat_id,
      #       tracker.message_id,
      #     )
      #   except ApiTelegramException:
      #     print("It failed. Again :<")

  def tracker_text(self, tpe, lang):
    service = LocalizedStrings().service
    hearts = UsefulStrings.hearts
    today = time.strftime(DATE_FORMAT)
    with Session(self.engine) as session:
      tpe_data = (
        session
        .query(
          Response.tpe, func.count(Response.score),
          func.sum(Response.score))
        .where(Response.date == today)
        .group_by(Response.tpe)
      ).all()
    count, total = 0, 0
    for _tpe, cnt, ttl in tpe_data:
      if tpe == _tpe:
        count = cnt
        total = ttl
    if count == 0:
      avg = 0
    else:
      avg = round(total / count)
    return service[lang]["today_text"].format(
      tpe,
      hearts[tpe][avg],
    )

  def dem_response(self, uid, key, answer):
    with Session(self.engine) as session:
      dkey = f"demog.{key}"
      try:
        meta = session.scalars(
          select(Meta)
          .where(Meta.key == dkey)
          .where(Meta.uid == uid)
        ).one()
        meta.value = answer
      except NoResultFound:
        meta = Meta(uid=uid, key=dkey, value=answer)
        session.add(meta)
      session.commit()

  def dem_finished(self, uid):
    with Session(self.engine) as session:
      try:
        session.scalars(
          select(Meta)
          .where(Meta.uid == uid)
          .where(Meta.key == "demog.year")
        ).one()
        return True
      except NoResultFound:
        return False

  def dem_wipe(self, uid):
    with Session(self.engine) as session:
      meta = session.scalars(
        select(Meta)
        .where(Meta.uid == uid)
        .where(Meta.key.contains("demog"))
      ).all()
      for met in meta:
        session.delete(met)
      session.commit()

  def new_user(self, uid, username, firstname):
    with Session(self.engine) as session:
      try:
        user = self._get_user_by_uid(session, uid)
        return None
      except NoResultFound:
        user = User(
          uid=uid, username=username, firstname=firstname,
          hearts="|".join(UsefulStrings.hearts["mood"])
        )
        session.add(user)
        session.commit()
      session.expunge(user)
    return user

  def user_exists(self, uid: int):
    with Session(self.engine) as session:
      try:
        self._get_user_by_uid(session, uid)
        return True
      except NoResultFound:
        return False

  def add_tracker(self, cid: int, mid: int, tpe: str, txt: str):
    with Session(self.engine) as session:
      tracker = Tracker(
        chat_id=cid, message_id=mid, tpe=tpe, current_text=txt)
      session.add(tracker)
      session.commit()

  def rm_user(self, uid):
    with Session(self.engine) as session:
      try:
        user = self._get_user_by_uid(session, uid)
      except NoResultFound:
        return
      meta = session.scalars(
        select(Meta)
        .where(Meta.uid == user.uid)
      ).all()
      session.delete(user)
      for m in meta:
        session.delete(m)
      session.commit()

  def check_arcana(self, uid):
    "Return True if you can draw an arcana today"
    with Session(self.engine) as session:
      arcanas = session.scalars(
        select(Arcana)
        .where(Arcana.uid == uid)
        .order_by(Arcana.id)
      ).all()
      if not arcanas:
        return True
      last_arcana = arcanas[-1]
      lad = dtt.datetime.strptime(last_arcana.date, DATE_FORMAT)
    if dtt.datetime.today() - lad < dtt.timedelta(days=7):
      return False
    return True

  def add_arcana(self, uid, is_jp, s1=None, s2=None):
    with Session(self.engine) as session:
      arcana = Arcana(uid=uid, date=dtt.date.today().strftime(DATE_FORMAT), isjp=is_jp, s1=s1, s2=s2)
      session.add(arcana)
      session.commit()
      session.refresh(arcana)
      session.expunge(arcana)
    return arcana

  def update_arcana_score(self, uid, date, s1=None, s2=None):
    with Session(self.engine) as session:
      try:
        arcana = session.scalars(
          select(Arcana)
          .where(Arcana.uid == uid)
          .where(Arcana.date == date)
        ).one()
      except NoResultFound:
        return None  # Can happen if dates got desynchronized.
      if s1:
        arcana.s1 = s1
      if s2:
        arcana.s2 = s2
      session.commit()
    return True

  def get_arcana_scores(self, uid, date):
    with Session(self.engine) as session:
      try:
        arcana = session.scalars(
          select(Arcana)
          .where(Arcana.uid == uid)
          .where(Arcana.date == date)
        ).one()
      except NoResultFound:
        return None  # Can happen if dates got desynchronized.
      return arcana.s1, arcana.s2

  @staticmethod
  def score_category(t2, t1, t0):
    if any([t is None for t in (t2, t1, t0)]):
        return "Unknown"
    d2 = t1 - t2
    d1 = t0 - t1
    if abs(d2) < 2 and abs(d1) < 2:
        # Stable
        if t0 < 2:
            return "Stable High"
        if t0 > 4:
            return "Stable Low"
        return "Stable Middle"
    if d2 > 2 and d1 < -2 or d2 < -2 and d1 > 2:
        return "Fluctuating"
    if d1 + d2 < 0:
        return "Decreasing"
    return "Increasing"

  def get_user_answers_category(self, uid, day: dtt.date):
    t2 = day - dtt.timedelta(days=2)
    t1 = day - dtt.timedelta(days=1)
    t0 = day
    score = self.score_category(*[self.get_day_response(uid, t) for t in (t2, t1, t0)])
    return score

  @staticmethod
  def _apply_response_filters(
    stmt,
    tpe: str,
    start_date: Optional[str],
    end_date: Optional[str],
    uid: Optional[int] = None,
    group_tag: Optional[str] = None,
  ):
    """Apply common response filters to a SQLAlchemy select statement."""
    stmt = stmt.where(Response.tpe == tpe)
    if uid is not None:
      stmt = stmt.where(Response.uid == uid)
    if start_date is not None:
      stmt = stmt.where(Response.date >= start_date)
    if end_date is not None:
      stmt = stmt.where(Response.date <= end_date)
    if group_tag is not None:
      member_subq = (
        select(association_table.c.left_id)
        .where(association_table.c.right_id == group_tag)
      )
      stmt = stmt.where(Response.uid.in_(member_subq))
    return stmt

  def get_group_stats(
    self,
    tag: Optional[str] = None,
    tpe: str = "mood",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
  ) -> list[dict[str, Any]]:
    """Compute response statistics aggregated per group."""
    with Session(self.engine) as session:
      group_stmt = select(Group).order_by(Group.tag)
      if tag is not None:
        group_stmt = group_stmt.where(Group.tag == tag)
      groups = session.scalars(group_stmt).all()
      results: list[dict[str, Any]] = []
      for group in groups:
        member_uids = session.scalars(
          select(association_table.c.left_id)
          .where(association_table.c.right_id == group.tag)
        ).all()
        if member_uids:
          resp_stmt = self._apply_response_filters(
            select(Response.uid, Response.score).where(Response.uid.in_(member_uids)),
            tpe=tpe,
            start_date=start_date,
            end_date=end_date,
          )
          rows = session.execute(resp_stmt).all()
        else:
          rows = []
        agg = _aggregate_scores([score for _, score in rows])
        results.append({
          "tag": group.tag,
          "name": group.name,
          "description": group.description,
          "member_count": len(set(member_uids)),
          "respondent_count": len({r_uid for r_uid, _ in rows}),
          **agg,
        })
      return results

  def get_weekday_stats(
    self,
    uid: Optional[int] = None,
    tpe: str = "mood",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    group_tag: Optional[str] = None,
  ) -> list[dict[str, Any]]:
    """Compute response statistics grouped by weekday (0=Monday..6=Sunday)."""
    with Session(self.engine) as session:
      stmt = self._apply_response_filters(
        select(Response.date, Response.score),
        tpe=tpe,
        start_date=start_date,
        end_date=end_date,
        uid=uid,
        group_tag=group_tag,
      )
      rows = session.execute(stmt).all()
    buckets: dict[int, list[int]] = {i: [] for i in range(7)}
    for date_str, score in rows:
      weekday = dtt.date.fromisoformat(date_str).weekday()
      buckets[weekday].append(score)
    return [
      {
        "weekday": weekday,
        "weekday_name": WEEKDAY_NAMES[weekday],
        **_aggregate_scores(buckets[weekday]),
      }
      for weekday in range(7)
    ]

  def get_demography_stats(
    self,
    demog_key: str,
    tpe: str = "mood",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    group_tag: Optional[str] = None,
  ) -> list[dict[str, Any]]:
    """Compute response statistics grouped by a demographic metadata key."""
    full_key = demog_key if demog_key.startswith("demog.") else f"demog.{demog_key}"
    short_key = full_key[len("demog."):]
    with Session(self.engine) as session:
      stmt = (
        select(Meta.value, Response.uid, Response.score)
        .join(Response, Response.uid == Meta.uid)
        .where(Meta.key == full_key)
      )
      stmt = self._apply_response_filters(
        stmt,
        tpe=tpe,
        start_date=start_date,
        end_date=end_date,
        group_tag=group_tag,
      )
      rows = session.execute(stmt).all()
    grouped_scores: dict[str, list[int]] = {}
    grouped_uids: dict[str, set[int]] = {}
    for value, r_uid, score in rows:
      grouped_scores.setdefault(value, []).append(score)
      grouped_uids.setdefault(value, set()).add(r_uid)
    return [
      {
        "key": short_key,
        "value": value,
        "user_count": len(grouped_uids[value]),
        **_aggregate_scores(grouped_scores[value]),
      }
      for value in sorted(grouped_scores)
    ]