"""The experiment filenames are independent of any database table."""
from __future__ import annotations

import re
from datetime import time
from pathlib import Path


PATTERN = re.compile(r"(?P<tray>[0-9]{3,6})_(?P<row>[1-9][0-9]*)x(?P<column>[1-9][0-9]*)_Day(?P<day>[1-9][0-9]*)_(?P<capture>[1-4])\.png")
HOURLY_PATTERN=re.compile(r"(?P<tray>[0-9]{1,6})_(?P<row>[1-9][0-9]*)x(?P<column>[1-9][0-9]*)_Day(?P<day>[1-9][0-9]*)_(?P<clock>[0-9]{6})\.png")


def normalize_clock(value: str) -> str:
    value=str(value).strip()
    # HH.MM is clock notation, never a decimal number of hours.
    if re.fullmatch(r"[0-9]{2}\.[0-9]{2}",value):
        value=value.replace('.',':')
    if re.fullmatch(r"[0-9]{2}:[0-9]{2}(?::[0-9]{2})?",value):
        parts=list(map(int,value.split(':')))
        stamp=time(parts[0],parts[1],parts[2] if len(parts)==3 else 0)
    elif re.fullmatch(r"[0-9]{6}",value):
        stamp=time(int(value[:2]),int(value[2:4]),int(value[4:]))
    else:
        raise ValueError("Enter Hour as HH.MM, for example 07.27 for 07:27. HH:MM and HH:MM:SS are also accepted; use the 24-hour clock.")
    return stamp.strftime('%H%M%S')


def validate_hourly_timepoint(day: int,capture_time: str) -> tuple[int,str]:
    day=int(day)
    if not 1<=day<=10000:
        raise ValueError('Experiment day must be between 1 and 10000.')
    return day,normalize_clock(capture_time)


def frame_filename(tray: str,day: int,capture_time: str) -> str:
    day,clock=validate_hourly_timepoint(day,capture_time)
    if not re.fullmatch(r'[0-9]{1,6}',str(tray)):
        raise ValueError('Enter a tray number containing 1–6 digits.')
    return f'{tray}_Day{day}_{clock}.png'


def hourly_frame_assets(tray: str,day: int,capture_time: str) -> dict:
    name=frame_filename(tray,day,capture_time)
    stem=Path(name).stem
    return {'original':f'full_trays/{name}','rectified':f'rectified/{name}',
            'overlay':f'previews/{stem}_overlay.jpg','contact_sheet':f'previews/{stem}_contact_sheet.jpg'}


def validate_timepoint(day: int, capture_number: int) -> tuple[int,int]:
    day,capture_number = int(day),int(capture_number)
    if not 1<=day<=10000 or not 1<=capture_number<=4:
        raise ValueError("Day must be 1–10000 and capture number must be 1–4.")
    return day,capture_number


def seed_filename(tray: str,row: int,column: int,day: int,capture_number: int | None=None,*,capture_time: str | None=None) -> str:
    if capture_time is not None:
        day,suffix=validate_hourly_timepoint(day,capture_time)
    else:
        day,capture_number = validate_timepoint(day,capture_number)
        suffix=str(capture_number)
    if not re.fullmatch(r"[0-9]{1,6}" if capture_time is not None else r"[0-9]{3,6}",str(tray)) or row<1 or column<1:
        raise ValueError("A filename requires a 3–6 digit tray ID and positive row/column numbers.")
    return f"{tray}_{row}x{column}_Day{day}_{suffix}.png"


def parse_seed_filename(value: str) -> dict:
    hourly=HOURLY_PATTERN.fullmatch(Path(value).name)
    if hourly:
        result=hourly.groupdict()
        day,clock=validate_hourly_timepoint(result['day'],result.pop('clock'))
        result.update(row=int(result['row']),column=int(result['column']),day=day,capture=None,
                      naming_mode='manual_time',time_hhmmss=clock,
                      capture_time=f'{clock[:2]}:{clock[2:4]}:{clock[4:]}')
        return result
    match = PATTERN.fullmatch(Path(value).name)
    if not match:
        raise ValueError("Expected TRAY_ROWxCOLUMN_DayDAY_HHMMSS.png, e.g. 101_1x1_Day1_140000.png (legacy slot names are also readable).")
    result = match.groupdict()
    for key in ("row","column","day","capture"):
        result[key] = int(result[key])
    validate_timepoint(result["day"],result["capture"])
    return result


def filename_sort_key(value: str) -> tuple:
    record = parse_seed_filename(value)
    clock=record.get('time_hhmmss')
    seconds=(int(clock[:2])*3600+int(clock[2:4])*60+int(clock[4:])) if clock else record['capture']*21600
    return (int(record["tray"]),record["row"],record["column"],record["day"],seconds)
