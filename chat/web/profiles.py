"""계정마다 남겨 둔 것(내 정보)을 읽고 쓴다: 기업 정보, 관심 분야 태그, 검색 조건, 메모, 데일리 보고 받기.

관심 분야 태그는 데일리 보고의 주제(topics)와 늘 같게 맞춘다(keep_tags). 저장은 모두 이 클래스를 거친다.
"""
from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any, Callable

from .. import conditions, interests, tasks
if TYPE_CHECKING:
    from .site import Site


DAILY_TIMES = ('08:00', '09:00', '10:00', '13:00', '18:00')      # 설문의 "데일리 보고" 시각(받지 않음은 데일리 보고를 멈춰 둔다)


class Profiles:
    """내 정보 읽고 쓰기. 저장소 없이 띄운 서버(시험)에서는 메모리(loose, loose_profile)에 둔다."""

    def __init__(self, site: Site):
        self.site, self.database, self.briefing = site, site.database, site.briefing
        self.loose: dict[str, dict[str, Any]] = {}               # 계정 → 검색 조건
        self.loose_profile: dict[str, dict[str, Any]] = {}       # 계정 → 내 정보

    def mail_ok(self, user: str) -> bool:
        """그 계정에 메일을 보낼 수 있는지(주소가 있고, 메일 설정이 있고, 사용자가 메일 받기를 끄지 않았다)."""
        return bool(self.site.emails.get(user) and self.site.settings.mail.username and not (self.database is not None and self.read(user).get('mail_off')))

    def read(self, user: str) -> dict[str, Any]:
        """계정에 딸린 것: notes(에이전트의 메모), conditions(검색 조건), muted(데일리 보고에서 뺀 주제, 다시 더하지 않는다),
        topics_day·topics_at(자주 물은 주제를 마지막으로 살핀 날·때), start_note(예전 첫 만남이 적은 메모의 id), mail_off(메일 받기를 끔),
        company(내 정보의 기업 정보), tags(관심 분야 태그 = 데일리 보고의 주제), onboarding(첫 설문: done | later | 없음)."""
        data = self.database.profile(user) if self.database is not None else {}
        data.pop('updated', None)
        return data

    def save(self, user: str, **changes: Any) -> dict[str, Any]:
        data = {**self.read(user), **changes}
        self.database.save_profile(user, data, time.time())
        return data

    def conditions_of(self, user: str) -> dict[str, Any]:
        """입력창 아래에서 고른 검색 조건(지역·분야·기간). 분야는 지금 관심 분야 태그 가운데 것만 남는다."""
        return conditions.clean(self.read(user).get('conditions') if self.database is not None else self.loose.get(user), self.tags_of(user))

    def company_of(self, user: str) -> dict[str, Any]:
        """기업 정보(예전 검색 조건의 신청 주체는 기업 형태로 옮겨 읽는다)."""
        return interests.company_of(self.read(user) if self.database is not None else self.loose_profile.get(user, {}))

    def keep_company(self, user: str, company: dict[str, Any]) -> None:
        if self.database is None:
            self.loose_profile.setdefault(user, {})['company'] = company
        else:
            self.save(user, company=company)

    def tags_of(self, user: str) -> list[str]:
        """관심 분야 태그. 따로 저장한 적이 없는 예전 계정은 데일리 보고의 주제를 태그로 읽는다."""
        if self.database is None:
            return interests.clean_tags(self.loose_profile.get(user, {}).get('tags'))
        profile = self.read(user)
        if 'tags' in profile:
            return interests.clean_tags(profile['tags'])
        return interests.clean_tags((self.daily_of(user) or {}).get('topics') or [])

    def keep_conditions(self, user: str, chosen: dict[str, Any]) -> None:
        """검색 조건을 저장한다. 예전 신청 주체가 조건과 함께 사라지지 않게, 기업 정보를 처음 저장하는 때라면 옮긴 것을 함께 둔다."""
        if self.database is None:
            self.loose[user] = chosen
            return
        profile = self.read(user)
        self.save(user, conditions=chosen, **({} if 'company' in profile else {'company': interests.company_of(profile)}))

    def keep_tags(self, user: str, wanted: Any, added: list[str] | tuple[str, ...] = ()) -> list[str]:
        """관심 분야를 저장하고 데일리 보고의 주제와 검색 조건의 분야를 그것에 맞춘다. added: 에이전트가 스스로 더한 것(화면에 표시)."""
        tags = interests.clean_tags(wanted)
        if self.database is None:
            self.loose_profile.setdefault(user, {})['tags'] = tags
            self.loose[user] = conditions.clean(self.loose.get(user), tags)
            return tags
        profile = self.read(user)
        chosen = conditions.clean(profile.get('conditions'), tags)
        self.save(user, tags=tags, conditions=chosen, **({} if 'company' in profile else {'company': interests.company_of(profile)}))
        daily = self.daily_of(user)
        if daily is not None:
            self.database.save_task(user, {**daily, 'topics': tags, 'what': tasks.daily_what(tags, '·'.join(chosen['region'])),
                                           'added': tasks.added_topics({'topics': tags, 'added': [*(daily.get('added') or []), *added]})})
        return tags

    def raw(self, user: str) -> dict[str, Any]:
        return self.read(user) if self.database is not None else self.loose_profile.get(user, {})

    def keep_onboarding(self, user: str, value: str) -> None:
        """첫 설문을 어떻게 했는지(done | later). 한 번 정하면 설문이 저절로 뜨지 않는다."""
        if self.database is None:
            self.loose_profile.setdefault(user, {})['onboarding'] = value
        else:
            self.save(user, onboarding=value)

    def receive_of(self, user: str) -> dict[str, Any]:
        """설문의 "받아 보기": 데일리 보고의 시각·멈춤·메일(데일리 보고가 아직 없으면 만들 때의 기본값)."""
        daily = self.daily_of(user) if self.site.desk_on else None
        can_mail = self.site.desk_on and self.mail_ok(user)
        return {'available': self.site.desk_on, 'times': list(DAILY_TIMES), 'time': str(daily['time']) if daily else self.briefing.time,
                'off': bool(daily.get('paused')) if daily else False, 'mail': bool(daily.get('mail')) and can_mail if daily else can_mail, 'mail_ok': can_mail}

    def receive_changes(self, user: str, receive: dict[str, Any] | None) -> dict[str, Any]:
        """데일리 보고에 덧씌울 값(시각·멈춤·메일). 메일은 받을 수 있는 계정일 때만 켠다."""
        changes: dict[str, Any] = {}
        if not receive:
            return changes
        if 'time' in receive:
            changes.update({'paused': True} if not receive['time'] else {'time': receive['time'], 'paused': False})
        if 'mail' in receive:
            changes['mail'] = receive['mail'] and self.mail_ok(user)
        return changes

    def keep_receive(self, user: str, receive: dict[str, Any] | None) -> None:
        """설문 시트의 저장: 데일리 보고의 시각·멈춤·메일을 고친다. 데일리 보고가 없고 받겠다고 했으면 만든다(지금 하지는 않는다)."""
        changes = self.receive_changes(user, receive)
        if not self.site.desk_on or not changes:
            return
        daily = self.daily_of(user)
        if daily is not None:
            self.database.save_task(user, tasks.clean(changes, daily, self.briefing.time))
        elif not changes.get('paused'):
            topics, places = self.tags_of(user), '·'.join(self.conditions_of(user)['region'])
            self.database.save_task(user, tasks.clean({'title': tasks.DAILY_TITLE, 'what': tasks.daily_what(topics, places), 'topics': topics, 'kind': tasks.DAILY,
                                                       'mail': self.mail_ok(user), **changes}, None, self.briefing.time))

    def tools_for(self, user: str) -> tuple[Callable[[], dict[str, Any]], Callable[[dict[str, Any]], None]]:
        """update_profile 도구가 기업 정보를 읽고 쓰는 함수."""
        return (lambda: self.company_of(user)), (lambda company: self.keep_company(user, company))

    def note_for(self, user: str, local: Any) -> str:
        """모델에 덧붙이는 내 정보. local.profile 로 기업 정보를 읽게 해 두어, 답의 판정 칸을 내 정보와 맞추는 데 쓴다(judgements.fix_judgements)."""
        company = self.company_of(user)
        local.profile = lambda: self.company_of(user)      # 그 차례에 update_profile 로 바뀐 것까지 읽게(interests.profile_state)
        return interests.note(company, self.tags_of(user))

    def notes_of(self, user: str) -> list[dict[str, Any]]:
        return [entry for entry in self.read(user).get('notes') or [] if isinstance(entry, dict) and entry.get('id') and entry.get('text')]

    def daily_of(self, user: str) -> dict[str, Any] | None:
        return next((task for task in self.database.tasks(user) if task.get('kind') == tasks.DAILY), None)


def clean_receive(raw: Any) -> dict[str, Any] | None:
    """받은 "받아 보기": {time: "HH:MM" | ""(받지 않음), mail: bool}. 준 것만 남긴다. 형식이 틀리면 tasks.TaskError."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise tasks.TaskError('받아 보기의 형식이 잘못되었습니다')
    chosen: dict[str, Any] = {}
    if 'time' in raw:
        if raw['time'] not in ('', None) and not (isinstance(raw['time'], str) and re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', raw['time'])):
            raise tasks.TaskError('데일리 보고 시각은 "10:00" 같은 24시간 시각이어야 합니다')
        chosen['time'] = raw['time'] or ''
    if isinstance(raw.get('mail'), bool):
        chosen['mail'] = raw['mail']
    return chosen
