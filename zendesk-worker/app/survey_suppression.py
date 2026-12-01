from datetime import date, timedelta

from app.config import (
    SURVEY_TRIGGER_TAGS,
    SURVEY_LAST_SENT_FIELD_KEY,
    SURVEY_SUPPRESSION_DAYS,
    SURVEY_AUTOMATION_IDS,
)
from app.zendesk_api import (
    get_user,
    update_user_fields,
    get_automation,
    update_automation_conditions,
)


def _today():
    return date.today().isoformat()


# Per-survey cooldowns (added 2026-11-30). Each survey has its own last-sent
# date on the requester, so e.g. a CSAT doesn't block NPS. The shared
# last_survey_sent / SURVEY_* logic below is unchanged and still drives CSAT.
PER_SURVEY_COOLDOWNS = [
    {'tag': 'survey__nps', 'field': 'last_nps_sent', 'automation_id': '44065561366932', 'days': 90},
    {'tag': 'survey__special', 'field': 'last_special_sent', 'automation_id': '44783882955156', 'days': 90},
]


def _record_per_survey(ticket, tags):
    hits = [c for c in PER_SURVEY_COOLDOWNS if c['tag'] in tags]
    requester_id = ticket.get('requester_id')
    if not hits or not requester_id:
        return
    today = _today()
    user_fields = (get_user(requester_id).get('user_fields') or {})
    updates = {c['field']: today for c in hits
               if not (user_fields.get(c['field']) and user_fields.get(c['field']) >= today)}
    if updates:
        update_user_fields(requester_id, updates)
        print(f'Recorded per-survey cooldown for requester {requester_id}: {updates}', flush=True)


def record_survey_if_tagged(ticket):
    tags = {str(t).lower() for t in ticket.get('tags', [])}
    _record_per_survey(ticket, tags)
    if not tags & SURVEY_TRIGGER_TAGS:
        return

    requester_id = ticket.get('requester_id')
    if not requester_id:
        return

    user = get_user(requester_id)
    current = (user.get('user_fields') or {}).get(SURVEY_LAST_SENT_FIELD_KEY)
    today = _today()

    # Only advance the date forward - never overwrite with an older value,
    # and skip entirely if today's date is already recorded (keeps this
    # idempotent across the overlapping nightly incremental scan windows).
    if current and current >= today:
        return

    update_user_fields(requester_id, {SURVEY_LAST_SENT_FIELD_KEY: today})
    print(
        f'Recorded survey suppression for requester {requester_id} '
        f'(last_survey_sent={today})',
        flush=True,
    )


def refresh_survey_cutoff_conditions():
    """Keep each watched automation's cooldown cutoff date current.

    Each automation has an "any" condition pair on
    requester.custom_fields.last_survey_sent: not_present (never surveyed)
    OR less_than_equal <cutoff> (surveyed long enough ago). The cutoff has
    to be an absolute date, so it's refreshed here daily rather than using
    a relative operator Zendesk doesn't offer for this comparison.
    """
    cutoff = (date.today() - timedelta(days=SURVEY_SUPPRESSION_DAYS)).isoformat()
    field = f'requester.custom_fields.{SURVEY_LAST_SENT_FIELD_KEY}'

    for automation_id in SURVEY_AUTOMATION_IDS:
        automation = get_automation(automation_id)
        if not automation:
            print(f'Automation {automation_id} not found, skipping cutoff refresh.', flush=True)
            continue

        any_conditions = list(automation['conditions'].get('any', []))
        changed = False
        for c in any_conditions:
            if c.get('field') == field and c.get('operator') == 'less_than_equal':
                if c.get('value') != cutoff:
                    c['value'] = cutoff
                    changed = True

        if changed:
            update_automation_conditions(
                automation_id,
                {'all': automation['conditions']['all'], 'any': any_conditions},
                automation['actions'],
            )
            print(f'Refreshed survey cutoff for automation {automation_id} to {cutoff}.', flush=True)


def refresh_per_survey_cutoffs():
    """Keep each per-survey automation's cutoff date current (see PER_SURVEY_COOLDOWNS)."""
    for c in PER_SURVEY_COOLDOWNS:
        cutoff = (date.today() - timedelta(days=c['days'])).isoformat()
        field = f"requester.custom_fields.{c['field']}"
        automation = get_automation(c['automation_id'])
        if not automation:
            print(f"Automation {c['automation_id']} not found, skipping cutoff refresh.", flush=True)
            continue
        any_conditions = list(automation['conditions'].get('any', []))
        changed = False
        for cond in any_conditions:
            if cond.get('field') == field and cond.get('operator') == 'less_than_equal' and cond.get('value') != cutoff:
                cond['value'] = cutoff
                changed = True
        if changed:
            update_automation_conditions(
                c['automation_id'],
                {'all': automation['conditions']['all'], 'any': any_conditions},
                automation['actions'],
            )
            print(f"Refreshed {c['field']} cutoff for automation {c['automation_id']} to {cutoff}.", flush=True)
