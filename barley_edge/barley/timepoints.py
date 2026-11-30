"""Manually entered observation time, independent of the device acquisition audit."""
from datetime import date,datetime,timezone
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError

from .naming import normalize_clock


def manual_datetime(capture_date: str,capture_time: str,time_zone: str='Europe/London') -> dict:
    if not capture_date or not capture_time:
        raise ValueError('Enter the capture date and time manually before acquiring an image.')
    day=date.fromisoformat(str(capture_date))
    clock=normalize_clock(capture_time)
    naive=datetime(day.year,day.month,day.day,int(clock[:2]),int(clock[2:4]),int(clock[4:]))
    try: zone=ZoneInfo(time_zone)
    except ZoneInfoNotFoundError as exc: raise ValueError('Choose a valid capture time zone, for example Europe/London or UTC.') from exc
    candidates=[]
    for fold in (0,1):
        local=naive.replace(tzinfo=zone,fold=fold)
        utc=local.astimezone(timezone.utc)
        if utc.astimezone(zone).replace(tzinfo=None)==naive and not any(x.utcoffset()==local.utcoffset() for x in candidates):
            candidates.append(local)
    if not candidates:
        raise ValueError('This local clock time does not exist because the clocks change. Choose a valid time or use UTC.')
    if len(candidates)>1:
        raise ValueError('This local clock time occurs twice because the clocks change. Use an explicit offset with --captured-at, or use UTC.')
    return from_aware_datetime(candidates[0].isoformat(),time_zone)


def from_aware_datetime(value: str,time_zone: str='Europe/London') -> dict:
    stamp=datetime.fromisoformat(str(value).replace('Z','+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('A complete capture timestamp requires a UTC offset or Z.')
    local=stamp.astimezone(ZoneInfo(time_zone))
    return {'captured_at_utc':stamp.astimezone(timezone.utc).isoformat(),
            'capture_datetime_local':local.isoformat(),'capture_date':local.date().isoformat(),
            'capture_time':local.strftime('%H:%M:%S'),'filename_time':local.strftime('%H%M%S'),
            'capture_time_zone':time_zone,'time_input_source':'manual'}
