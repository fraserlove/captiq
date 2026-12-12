from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from dateutil.parser import parse

from captiq.exceptions import CaptiqError
from captiq.providers.types import Demerger
from captiq.types import ISIN
from captiq.logging import logger

BUILTIN_DEMERGERS = resources.files('captiq') / 'data' / 'demergers.yaml'

def _parse_ratio(value: Any) -> Decimal:
    '''Parse a ratio given either as 'child:parent' (e.g. '1:5') or as a number of child shares per parent share.'''
    text = str(value).strip()
    if ':' in text:
        child, parent = text.split(':', 1)
        return Decimal(child.strip()) / Decimal(parent.strip())
    return Decimal(text)

def _parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return parse(str(value)).date()

def _parse_entry(entry: Mapping[str, Any], source: str) -> Demerger:
    try:
        cost_apportionment = entry.get('cost_apportionment')
        demerger = Demerger(
            parent=ISIN(str(entry['parent']).strip()),
            child=ISIN(str(entry['child']).strip()),
            date=_parse_date(entry['date']),
            ratio=_parse_ratio(entry['ratio']),
            parent_name=str(entry.get('parent_name', '')),
            child_name=str(entry.get('child_name', '')),
            cost_apportionment=Decimal(str(cost_apportionment)) if cost_apportionment is not None else None,
        )
    except (KeyError, ValueError, TypeError, InvalidOperation) as ex:
        raise CaptiqError(f'Invalid demerger entry in {source}: {dict(entry)} ({repr(ex)})')

    if demerger.ratio <= 0:
        raise CaptiqError(f'Invalid demerger ratio in {source}: {dict(entry)}')
    if demerger.cost_apportionment is not None and not 0 <= demerger.cost_apportionment <= 1:
        raise CaptiqError(f'Demerger cost apportionment must be between 0 and 1 in {source}: {dict(entry)}')

    return demerger

def _parse_demergers(text: str, source: str) -> list[Demerger]:
    entries = yaml.safe_load(text) or []
    if not isinstance(entries, list):
        raise CaptiqError(f'Expected a list of demergers in {source}')
    return [_parse_entry(entry, source) for entry in entries]

def load_demergers(user_file: Path | None = None) -> Sequence[Demerger]:
    '''
    Load the known demergers shipped with captiq, plus any demergers defined in a user file. Entries in the user
    file take precedence over built-in entries for the same parent and child securities.
    '''
    demergers = {(d.parent, d.child): d for d in _parse_demergers(BUILTIN_DEMERGERS.read_text(encoding='utf-8'), 'built-in demergers')}

    if user_file and Path(user_file).exists():
        logger.debug(f'Loading demergers from {user_file}')
        for d in _parse_demergers(Path(user_file).read_text(encoding='utf-8'), str(user_file)):
            if builtin := demergers.get((d.parent, d.child)):
                d = replace(d, parent_name=d.parent_name or builtin.parent_name, child_name=d.child_name or builtin.child_name)
            demergers[(d.parent, d.child)] = d

    return sorted(demergers.values(), key=lambda d: d.date)
